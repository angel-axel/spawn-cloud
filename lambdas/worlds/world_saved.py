"""Eventos de S3 de los mundos.

sessions/<roleId>:<instanceId>/<epochMs>[.final].tar.zst
    La instancia sube aquí cada guardado. Su permiso solo alcanza esa carpeta (la
    de su propio instanceId) y no puede escribir el mundo directamente: el puente
    INSTANCE# dice de qué usuario y mundo es. Si cabe en el almacenamiento:
      .final  (la instancia terminó bien: apagado, inactividad, sin saldo, aviso Spot)
              -> world.tar.zst, el mundo principal, y se borra el slot de seguridad
      sin .final (autoguardado cada 5 min durante la partida)
              -> live.tar.zst, el slot de seguridad; el mundo principal no se toca
    Si no cabe, se descarta y el usuario se queda con lo anterior (la página avisa;
    en el guardado final también llega un correo).

worlds/<userId>/<worldId>/world.tar.zst
    Cambió el mundo vigente (un guardado aceptado o una restauración): se anotan
    sizeBytes y etag. El tamaño sale de S3 y no de la instancia, que no es confiable.
"""

import re
import time
import urllib.parse

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger
from servers_common import bridge_for_instance
from worlds_common import (
    WORLDS_BUCKET,
    bytes_to_gb,
    get_profile,
    get_world,
    live_s3_key,
    num,
    s3,
    send_email,
    storage_limit,
    storage_used,
    txt,
    world_key,
    world_s3_key,
)

SESSION_RE = re.compile(r"^sessions/[A-Z0-9]+:(i-[0-9a-f]{8,17})/(\d{1,16})(\.final)?\.tar\.zst$")


def _discard(key: str) -> None:
    s3.delete_object(Bucket=WORLDS_BUCKET, Key=key)


def _session_upload(key: str, size: int) -> str:
    m = SESSION_RE.match(key)
    if not m:
        _discard(key)
        return "ignorado"
    bridge = bridge_for_instance(m.group(1))
    if not bridge or "worldId" not in bridge:
        _discard(key)
        return "sin sesión"
    user_id, world_id, ts = bridge["userId"]["S"], bridge["worldId"]["S"], int(m.group(2))

    world = get_world(user_id, world_id)
    if not world:
        _discard(key)
        return "mundo borrado"
    # Los eventos de S3 pueden llegar desordenados: uno más viejo que el último
    # aceptado no debe pisarlo. Igual (==) es un reintento de este mismo evento.
    if ts < num(world, "lastIncomingTs"):
        _discard(key)
        return "viejo"

    final = bool(m.group(3))
    used = storage_used(user_id)
    limit = storage_limit(get_profile(user_id))
    # Lo que este guardado reemplaza no se cuenta doble: el final reemplaza el mundo
    # principal y libera el slot de seguridad; un autoguardado reemplaza el slot
    replaced = num(world, "liveSizeBytes") + (num(world, "sizeBytes") if final else 0)
    if used - replaced + size > limit:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=world_key(user_id, world_id),
            UpdateExpression="SET lastSaveRejectedAt = :t, lastSaveRejectedBytes = :s",
            ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeValues={":t": {"N": str(int(time.time()))}, ":s": {"N": str(size)}},
        )
        _discard(key)
        if final:  # los autoguardados no mandan correo: serían uno cada 5 minutos
            send_email(user_id, "Spawn Cloud: tu mundo no se pudo guardar", (
                f"El último guardado de tu mundo \"{txt(world, 'name')}\" pesa {bytes_to_gb(size)} GB y no "
                f"cabe en tu almacenamiento ({bytes_to_gb(limit)} GB, contando tus otros mundos y copias).\n\n"
                "Te quedaste con la versión guardada anteriormente. Para que se vuelva a guardar, "
                "reserva más GB o borra copias de seguridad y mundos que no uses."
            ), title="Tu mundo no se pudo guardar", icon="world")
        logger.warning("Guardado rechazado %s: %d bytes, tope %d", key, size, limit)
        return "rechazado"

    now = str(int(time.time()))
    if final:
        update = ("SET lastIncomingTs = :ts, sizeBytes = :s, lastSavedAt = :t "
                  "REMOVE lastSaveRejectedAt, lastSaveRejectedBytes, liveSizeBytes, liveSavedAt")
    else:
        update = ("SET lastIncomingTs = :ts, liveSizeBytes = :s, liveSavedAt = :t "
                  "REMOVE lastSaveRejectedAt, lastSaveRejectedBytes")
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=world_key(user_id, world_id),
            UpdateExpression=update,
            ConditionExpression="attribute_exists(pk) AND "
                                "(attribute_not_exists(lastIncomingTs) OR lastIncomingTs <= :ts)",
            ExpressionAttributeValues={":ts": {"N": str(ts)}, ":s": {"N": str(size)}, ":t": {"N": now}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        _discard(key)  # llegó uno más nuevo mientras revisábamos
        return "viejo"

    # copy (no copy_object) para que funcione con archivos de más de 5 GB
    if final:
        s3.copy({"Bucket": WORLDS_BUCKET, "Key": key}, WORLDS_BUCKET, world_s3_key(user_id, world_id))
        s3.delete_object(Bucket=WORLDS_BUCKET, Key=live_s3_key(user_id, world_id))
    else:
        s3.copy({"Bucket": WORLDS_BUCKET, "Key": key}, WORLDS_BUCKET, live_s3_key(user_id, world_id))
    _discard(key)
    return "guardado" if final else "autoguardado"


def _current(key: str, size: int, etag: str) -> str:
    parts = key.split("/")
    # worlds / <userId> / <worldId> / world.tar.zst
    if len(parts) != 4 or parts[0] != "worlds" or parts[3] != "world.tar.zst":
        return "ignorado"
    user_id, world_id = parts[1], parts[2]
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=world_key(user_id, world_id),
            UpdateExpression="SET sizeBytes = :s, etag = :e, lastSavedAt = :t",
            ConditionExpression="attribute_exists(pk)",  # ignora mundos ya borrados
            ExpressionAttributeValues={":s": {"N": str(size)}, ":e": {"S": etag},
                                       ":t": {"N": str(int(time.time()))}},
        )
        return "actualizado"
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.info("Mundo %s ya no existe; se ignora el guardado", key)
        return "mundo borrado"


def main(event, context):
    summary = {}
    for record in event.get("Records", []):
        obj = record["s3"]["object"]
        key = urllib.parse.unquote_plus(obj["key"])
        size = int(obj.get("size", 0))
        if key.startswith("sessions/"):
            result = _session_upload(key, size)
        else:
            result = _current(key, size, obj.get("eTag", ""))
        summary[result] = summary.get(result, 0) + 1
    return summary
