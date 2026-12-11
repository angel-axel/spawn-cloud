"""Mundos, copias de seguridad y almacenamiento (código compartido).

Registros, todos bajo USER#<userId>:
  PROFILE                          email, balanceCents y la reserva de almacenamiento:
                                   storageExtraGb, storagePeriodEnd, storageRenewGb,
                                   storageShard="HAS" mientras tenga GB reservados
  WORLD#<worldId>                  name, worldVersion, sizeBytes, backupIntervalMinutes,
                                   loader (vanilla|forge), gameVersion, forgeVersion, modsJson,
                                   backupShard + nextBackupAt,
                                   lastIncomingTs, lastSaveRejectedAt/Bytes
  BACKUP#<worldId>#<backupId>      kind (auto|manual), sizeBytes, s3Key
  STORAGE#<ulid>                   cada compra o renovación de GB (auditoría)

S3:
  worlds/<userId>/<worldId>/world.tar.zst                el mundo vigente
  worlds/<userId>/<worldId>/backups/<backupId>.tar.zst
  sessions/<rol>:<instanceId>/<epochMs>.tar.zst          lo que sube la instancia;
                                                         world_saved decide si entra

Almacenamiento: 1 GB gratis + los GB reservados (prepago, por periodos de 30 días).
El espacio usado es la suma de sizeBytes (un Query), no un listado de S3.
"""

import json
import os
import time

import boto3
from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger
from email_template import render as render_email, text_version

GB = 1024 ** 3
FREE_BYTES = 1 * GB
PRICE_CENTS_PER_GB_MONTH = 200          # $2.00 MXN por GB por periodo
PERIOD_SECONDS = 30 * 24 * 3600
MAX_EXTRA_GB = 99                       # 100 GB en total con el gratis
WARN_RATIO = 0.75                       # advertencia al llegar al 75% del máximo de un mundo
RENEW_NOTICE_SECONDS = 3 * 24 * 3600    # aviso por correo si no alcanzará el saldo
MAX_WORLDS = 5
# Copias automáticas: de 5 en 5 minutos hasta una hora (0 = desactivadas).
# Solo se guarda la más reciente: cada nueva reemplaza a la anterior, así una
# copia cada 5 minutos no se come el almacenamiento. Las manuales no se tocan.
BACKUP_INTERVALS_MINUTES = [0] + list(range(5, 61, 5))
AUTO_BACKUPS_KEPT = 1
EMAIL_COOLDOWN_SECONDS = 24 * 3600
BACKUP_INDEX = "BackupIndex"
BACKUP_SHARD = "SCHEDULED"
STORAGE_INDEX = "StorageIndex"
STORAGE_SHARD = "HAS"

WORLDS_BUCKET = os.environ.get("WORLDS_BUCKET", "")
SES_FROM = os.environ.get("SES_FROM_ADDRESS", "")
SITE_URL = os.environ.get("SITE_URL", "")

s3 = boto3.client("s3")
ses = boto3.client("sesv2")


# --- Llaves y rutas ---
def profile_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}}


def world_key(user_id: str, world_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"WORLD#{world_id}"}}


def backup_key(user_id: str, world_id: str, backup_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"BACKUP#{world_id}#{backup_id}"}}


def world_s3_key(user_id: str, world_id: str) -> str:
    return f"worlds/{user_id}/{world_id}/world.tar.zst"


def live_s3_key(user_id: str, world_id: str) -> str:
    """Slot de seguridad: el último autoguardado de la partida en curso.

    El mundo principal (world.tar.zst) solo cambia con el guardado final, cuando la
    instancia termina bien. Mientras se juega, cada autoguardado reemplaza este
    archivo; al llegar el guardado final se borra. Si la instancia muere sin guardar
    al final, queda aquí y el usuario lo puede recuperar.
    """
    return f"worlds/{user_id}/{world_id}/live.tar.zst"


def backup_s3_key(user_id: str, world_id: str, backup_id: str) -> str:
    return f"worlds/{user_id}/{world_id}/backups/{backup_id}.tar.zst"


def num(item: dict, field: str, default: int = 0) -> int:
    return int(item[field]["N"]) if field in item else default


def txt(item: dict, field: str, default=None):
    return item[field]["S"] if field in item else default


def bytes_to_gb(b: int) -> float:
    # 6 decimales (~1 KB): un mundo recién creado pesa pocos MB y con 3 decimales se veía como 0
    return round(b / GB, 6)


# --- Lectura ---
def get_profile(user_id: str) -> dict:
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=profile_key(user_id), ConsistentRead=True)
    return res.get("Item", {})


def get_world(user_id: str, world_id: str) -> dict | None:
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=world_key(user_id, world_id), ConsistentRead=True)
    return res.get("Item")


def _query_prefix(user_id: str, prefix: str) -> list[dict]:
    items, start = [], None
    while True:
        kw = {
            "TableName": TABLE_NAME,
            "KeyConditionExpression": "pk = :pk AND begins_with(sk, :p)",
            "ExpressionAttributeValues": {":pk": {"S": f"USER#{user_id}"}, ":p": {"S": prefix}},
            "ConsistentRead": True,
        }
        if start:
            kw["ExclusiveStartKey"] = start
        res = dynamodb.query(**kw)
        items += res.get("Items", [])
        start = res.get("LastEvaluatedKey")
        if not start:
            return items


def list_worlds(user_id: str) -> list[dict]:
    return _query_prefix(user_id, "WORLD#")


def list_backups(user_id: str, world_id: str | None = None) -> list[dict]:
    # El sk lleva el ULID, así que salen de la más vieja a la más nueva
    return _query_prefix(user_id, f"BACKUP#{world_id}#" if world_id else "BACKUP#")


def storage_used(user_id: str) -> int:
    # El slot de seguridad también ocupa espacio mientras existe
    worlds = sum(num(w, "sizeBytes") + num(w, "liveSizeBytes") for w in list_worlds(user_id))
    backups = sum(num(b, "sizeBytes") for b in list_backups(user_id))
    return worlds + backups


def storage_limit(profile: dict) -> int:
    return FREE_BYTES + num(profile, "storageExtraGb") * GB


def period_active(profile: dict, now: int) -> bool:
    return num(profile, "storageExtraGb") > 0 and num(profile, "storagePeriodEnd") > now


def reserve_price_cents(gb: int, profile: dict, now: int) -> int:
    """Precio de agregar `gb` ahora.

    Sin periodo activo es el mes completo. Con periodo activo vence en la misma
    fecha que la primera compra, así que se cobra solo lo que falta (hacia arriba).
    """
    full = gb * PRICE_CENTS_PER_GB_MONTH
    if not period_active(profile, now):
        return full
    left = num(profile, "storagePeriodEnd") - now
    return max(1, -(-full * left // PERIOD_SECONDS))


def gb_needed(used_bytes: int) -> int:
    """GB extra mínimos para que lo usado quepa (redondeado hacia arriba)."""
    return max(0, -(-(used_bytes - FREE_BYTES) // GB))


def renew_gb(profile: dict, used_bytes: int) -> int:
    # Lo que eligió el usuario, pero nunca menos de lo que ya ocupa
    chosen = num(profile, "storageRenewGb", num(profile, "storageExtraGb"))
    return max(chosen, gb_needed(used_bytes))


def world_quota(world: dict, used_bytes: int, limit_bytes: int) -> dict:
    """Máximo que puede pesar este mundo con lo que ocupan los demás y las copias."""
    size = num(world, "sizeBytes")
    max_bytes = max(0, limit_bytes - (used_bytes - size))
    return {"maxBytes": max_bytes,
            "warning": max_bytes > 0 and size >= max_bytes * WARN_RATIO}


def remember_email(user_id: str, email: str | None) -> None:
    # El correo viene del token de Cognito; se copia al perfil para los avisos de SES
    if email:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=profile_key(user_id),
            UpdateExpression="SET email = :e",
            ExpressionAttributeValues={":e": {"S": email}},
        )


# --- Regla de espacio para una copia nueva ---
def check_backup_fits(user_id: str, profile: dict, new_size: int, freed_size: int) -> str | None:
    """None si cabe; si no, el motivo (se le muestra al usuario).

    freed_size es la copia vieja que se va a rotar, para no contarla doble.
    """
    used = storage_used(user_id)
    after = used - freed_size + new_size
    limit = storage_limit(profile)
    if after > limit:
        return (f"La copia necesita {bytes_to_gb(new_size)} GB y tu espacio quedaría en "
                f"{bytes_to_gb(after)} GB, más que tus {bytes_to_gb(limit)} GB disponibles.")
    return None


def backup_interval_minutes(world: dict) -> int:
    """Intervalo de copias del mundo en minutos (0 = desactivadas).

    Los mundos creados antes del cambio guardaban backupIntervalHours (6 h o
    más); quedan en una copia por hora, que es el intervalo más largo de ahora.
    """
    if "backupIntervalMinutes" in world:
        return num(world, "backupIntervalMinutes")
    return 60 if num(world, "backupIntervalHours") else 0


# --- Correos por SES ---
def send_email(user_id: str, subject: str, body: str, cooldown: bool = True,
               title: str | None = None, icon: str = "logo") -> bool:
    """Manda un correo al usuario. True si se envió.

    Con cooldown solo sale uno al día (avisos que se pueden repetir cada hora).
    El cooldown es una escritura condicional: si dos Lambdas avisan a la vez,
    solo una pasa. Los avisos de vencimiento no lo usan: tienen su propio control.
    """
    profile = get_profile(user_id)
    email = txt(profile, "email")
    if not email or not SES_FROM:
        logger.warning("Sin correo o remitente para avisar a %s: %s", user_id, subject)
        return False

    if cooldown:
        now = int(time.time())
        try:
            dynamodb.update_item(
                TableName=TABLE_NAME, Key=profile_key(user_id),
                UpdateExpression="SET lastStorageEmailAt = :now",
                ConditionExpression="attribute_not_exists(lastStorageEmailAt) OR lastStorageEmailAt < :limit",
                ExpressionAttributeValues={":now": {"N": str(now)},
                                           ":limit": {"N": str(now - EMAIL_COOLDOWN_SECONDS)}},
            )
        except ClientError as err:
            if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    # body: párrafos separados por línea en blanco
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    title = title or subject.removeprefix("Spawn Cloud: ")
    button = ("Ir a Spawn Cloud", SITE_URL) if SITE_URL else None
    ses.send_email(
        FromEmailAddress=SES_FROM,
        Destination={"ToAddresses": [email]},
        Content={"Simple": {
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": {
                "Html": {"Data": render_email(title=title, paragraphs=paragraphs, icon=icon, button=button,
                                              preheader=paragraphs[0][:120] if paragraphs else ""),
                         "Charset": "UTF-8"},
                "Text": {"Data": text_version(title, paragraphs, button=button), "Charset": "UTF-8"},
            },
        }},
    )
    logger.info("Correo enviado a %s: %s", user_id, subject)
    return True


def send_storage_email(user_id: str, subject: str, reason: str) -> bool:
    """Aviso de copia de seguridad que no cupo (máximo uno al día)."""
    profile = get_profile(user_id)
    used = storage_used(user_id)
    limit = storage_limit(profile)
    return send_email(user_id, subject, (
        f"{reason}\n\n"
        f"Espacio usado: {bytes_to_gb(used)} GB de {bytes_to_gb(limit)} GB "
        f"(1 GB gratis + los GB que reservaste).\n\n"
        "Para seguir guardando copias de seguridad puedes:\n"
        "  - Borrar copias o mundos que ya no necesites, o\n"
        "  - Reservar más GB de almacenamiento.\n\n"
        "Tu mundo se sigue guardando mientras quepa; esto solo afecta las copias de seguridad."
    ), title="No se pudo hacer tu copia de seguridad", icon="chest")


# --- Crear y borrar copias ---
def create_backup(user_id: str, world_id: str, backup_id: str, kind: str, label: str,
                  src: str | None = None) -> dict:
    # La copia es del lado de S3: la Lambda no descarga el mundo
    src = src or world_s3_key(user_id, world_id)
    dst = backup_s3_key(user_id, world_id, backup_id)
    s3.copy({"Bucket": WORLDS_BUCKET, "Key": src}, WORLDS_BUCKET, dst)  # por partes si pasa de 5 GB
    head = s3.head_object(Bucket=WORLDS_BUCKET, Key=dst)
    item = {
        **backup_key(user_id, world_id, backup_id),
        "label": {"S": label[:60]},
        "kind": {"S": kind},
        "sizeBytes": {"N": str(head["ContentLength"])},
        "s3Key": {"S": dst},
        "createdAt": {"N": str(int(time.time()))},
    }
    dynamodb.put_item(TableName=TABLE_NAME, Item=item)
    return item


def delete_backup(user_id: str, backup_item: dict) -> None:
    s3.delete_object(Bucket=WORLDS_BUCKET, Key=txt(backup_item, "s3Key"))
    dynamodb.delete_item(TableName=TABLE_NAME,
                         Key={"pk": backup_item["pk"], "sk": backup_item["sk"]})


def world_mods(world: dict) -> list[dict]:
    """Mods de un mundo Forge (lista vacía en Vanilla)."""
    return json.loads(txt(world, "modsJson", "[]"))


def world_loader(world: dict) -> str:
    return txt(world, "loader", "vanilla")


def delete_world_data(user_id: str, world_id: str) -> None:
    """Borra copias, archivo en S3 y registro del mundo (en ese orden: si algo
    falla a la mitad, el mundo sigue listado y se puede volver a intentar)."""
    for b in list_backups(user_id, world_id):
        delete_backup(user_id, b)
    s3.delete_object(Bucket=WORLDS_BUCKET, Key=live_s3_key(user_id, world_id))
    s3.delete_object(Bucket=WORLDS_BUCKET, Key=world_s3_key(user_id, world_id))
    dynamodb.delete_item(TableName=TABLE_NAME, Key=world_key(user_id, world_id))


def freshest_source(user_id: str, world_id: str, world: dict | None = None) -> tuple[str, dict] | None:
    """(clave en S3, head) de la versión más nueva del mundo para copiarla.

    Durante una partida (o si una terminó mal) es el slot de seguridad; si no, el
    mundo principal. None si el mundo nunca se ha guardado de ninguna forma.
    """
    world = world or get_world(user_id, world_id) or {}
    if num(world, "liveSizeBytes"):
        try:
            key = live_s3_key(user_id, world_id)
            return key, s3.head_object(Bucket=WORLDS_BUCKET, Key=key)
        except ClientError as err:
            if err.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
                raise
    head = world_object_head(user_id, world_id)
    return (world_s3_key(user_id, world_id), head) if head else None


def world_object_head(user_id: str, world_id: str) -> dict | None:
    # None si el mundo nunca se ha guardado (se creó pero no se ha jugado)
    try:
        return s3.head_object(Bucket=WORLDS_BUCKET, Key=world_s3_key(user_id, world_id))
    except ClientError as err:
        if err.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
