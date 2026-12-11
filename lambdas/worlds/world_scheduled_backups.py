"""Copias automáticas (EventBridge Scheduler, cada 5 minutos).

Toma del BackupIndex los mundos con nextBackupAt vencido. Por mundo:
  - Si no ha cambiado desde la última copia (mismo ETag), no copia.
  - Si la copia no cabe en el tope o no hay saldo, guarda el motivo en
    lastBackupError y avisa por correo.
  - Si cabe, crea la nueva y luego borra la automática anterior (solo se
    guarda una), para que nunca haya un momento sin copia.
Siempre reprograma nextBackupAt = ahora + intervalo (5 a 60 minutos).
"""

import time

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger, new_ulid
from worlds_common import (
    AUTO_BACKUPS_KEPT,
    BACKUP_INDEX,
    BACKUP_SHARD,
    backup_interval_minutes,
    check_backup_fits,
    create_backup,
    delete_backup,
    freshest_source,
    get_profile,
    list_backups,
    num,
    send_storage_email,
    txt,
    world_key,
)

MAX_PER_RUN = 200  # lo que no alcance se queda vencido y sale en la siguiente vuelta
# El scheduler corre cada 5 minutos y puede llegar unos segundos antes o después:
# sin este margen, un mundo "cada 5 minutos" se saltaría vueltas y quedaría cada 10
SCHEDULE_SLACK_SECONDS = 60


def _due_worlds(now: int) -> list[dict]:
    items, start = [], None
    while len(items) < MAX_PER_RUN:
        kw = {
            "TableName": TABLE_NAME, "IndexName": BACKUP_INDEX,
            "KeyConditionExpression": "backupShard = :s AND nextBackupAt <= :now",
            "ExpressionAttributeValues": {":s": {"S": BACKUP_SHARD}, ":now": {"N": str(now)}},
            "Limit": MAX_PER_RUN - len(items),
        }
        if start:
            kw["ExclusiveStartKey"] = start
        res = dynamodb.query(**kw)
        items += res.get("Items", [])
        start = res.get("LastEvaluatedKey")
        if not start:
            break
    return items


def _finish(user_id: str, world_id: str, interval_min: int, now: int, **fields) -> None:
    # fields con None se borran (p. ej. limpiar lastBackupError tras una copia buena)
    sets = ["nextBackupAt = :next"]
    values = {":next": {"N": str(now + interval_min * 60 - SCHEDULE_SLACK_SECONDS)}}
    removes = []
    for k, v in fields.items():
        if v is None:
            removes.append(k)
        else:
            sets.append(f"{k} = :{k}")
            values[f":{k}"] = {"S": v}
    expr = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
    dynamodb.update_item(TableName=TABLE_NAME, Key=world_key(user_id, world_id),
                         UpdateExpression=expr, ExpressionAttributeValues=values,
                         ConditionExpression="attribute_exists(pk)")


def _claim(user_id: str, world_id: str, due_at: int, now: int) -> bool:
    """Aparta el mundo para esta vuelta. Con una vuelta cada 5 minutos, una copia
    grande puede seguir en curso cuando arranca la siguiente: solo la que mueve
    nextBackupAt primero lo procesa, así no salen dos copias del mismo mundo."""
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=world_key(user_id, world_id),
            UpdateExpression="SET nextBackupAt = :busy",
            ConditionExpression="nextBackupAt = :due",
            # Si la Lambda muere a la mitad, el mundo se reintenta en 15 minutos
            ExpressionAttributeValues={":busy": {"N": str(now + 15 * 60)}, ":due": {"N": str(due_at)}},
        )
        return True
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def process_world(w: dict, now: int) -> str:
    user_id = txt(w, "pk").removeprefix("USER#")
    world_id = txt(w, "sk").removeprefix("WORLD#")
    # Se relee: el índice puede traer un intervalo viejo si el usuario lo acaba de cambiar
    world = dynamodb.get_item(TableName=TABLE_NAME, Key=world_key(user_id, world_id),
                              ConsistentRead=True).get("Item")
    interval = backup_interval_minutes(world) if world else 0
    if not interval:
        return "desactivado"
    # Con el valor del índice (el que lo hizo vencer): si otra vuelta ya lo movió, falla
    if not _claim(user_id, world_id, num(w, "nextBackupAt"), now):
        return "en otra vuelta"

    # Durante una partida se copia el slot de seguridad (el último autoguardado);
    # fuera de ella, el mundo principal
    source = freshest_source(user_id, world_id, world)
    if not source:
        _finish(user_id, world_id, interval, now)
        return "sin guardar"
    src_key, head = source
    if head["ETag"] == txt(world, "lastBackupEtag"):
        _finish(user_id, world_id, interval, now, lastBackupError=None)
        return "sin cambios"

    autos = [b for b in list_backups(user_id, world_id) if txt(b, "kind") == "auto"]
    # +1 porque se va a agregar una; se cuenta su espacio como liberado
    to_delete = autos[:max(0, len(autos) - AUTO_BACKUPS_KEPT + 1)]
    freed = sum(num(b, "sizeBytes") for b in to_delete)

    reason = check_backup_fits(user_id, get_profile(user_id), head["ContentLength"], freed)
    if reason:
        _finish(user_id, world_id, interval, now, lastBackupError=reason)
        send_storage_email(
            user_id,
            "Spawn Cloud: no se pudo hacer la copia de seguridad de tu mundo",
            f"No se pudo hacer la copia automática de tu mundo \"{txt(world, 'name')}\". {reason}",
        )
        return "sin espacio"

    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    create_backup(user_id, world_id, new_ulid(), "auto", f"Automática {stamp}", src=src_key)
    for b in to_delete:
        delete_backup(user_id, b)
    _finish(user_id, world_id, interval, now,
            lastBackupEtag=head["ETag"], lastBackupError=None)
    return "copiado"


def main(event, context):
    now = int(time.time())
    due = _due_worlds(now)
    if not due:
        return {"due": 0}
    summary = {"due": len(due)}
    for w in due:
        try:
            result = process_world(w, now)
        except Exception:
            logger.exception("Error con la copia de %s", w.get("sk"))
            result = "error"
        summary[result] = summary.get(result, 0) + 1
    logger.info("Copias programadas: %s", summary)
    return summary
