"""Renovación de almacenamiento reservado (EventBridge Scheduler, cada 15 min).

Recorre a los usuarios con GB reservados (StorageIndex). Para cada uno:
  - Faltan 3 días o menos y el saldo no alcanzará: un correo de aviso por periodo.
  - Venció y hay saldo: se cobra otro periodo de 30 días (con los GB elegidos
    para renovar, pero nunca menos de lo que ocupa).
  - Venció sin saldo: se borran todas las copias y los mundos hasta dejar uno
    solo que quepa en el GB gratis (el que se jugó más recientemente), y se
    regresa al plan gratis. Si el servidor está encendido se espera a que se
    apague, para no borrar el mundo que se está usando.
"""

import time

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger, mxn_cents, new_ulid
from servers_common import get_server
from worlds_common import (
    FREE_BYTES,
    PERIOD_SECONDS,
    PRICE_CENTS_PER_GB_MONTH,
    RENEW_NOTICE_SECONDS,
    STORAGE_INDEX,
    STORAGE_SHARD,
    bytes_to_gb,
    delete_backup,
    delete_world_data,
    get_profile,
    list_backups,
    list_worlds,
    num,
    profile_key,
    renew_gb,
    send_email,
    storage_used,
    txt,
)


def _users() -> list[str]:
    users, start = [], None
    while True:
        kw = {"TableName": TABLE_NAME, "IndexName": STORAGE_INDEX,
              "KeyConditionExpression": "storageShard = :s",
              "ExpressionAttributeValues": {":s": {"S": STORAGE_SHARD}},
              "ProjectionExpression": "pk"}  # solo hace falta el id
        if start:
            kw["ExclusiveStartKey"] = start
        res = dynamodb.query(**kw)
        users += [i["pk"]["S"].removeprefix("USER#") for i in res.get("Items", [])]
        start = res.get("LastEvaluatedKey")
        if not start:
            return users


def _fmt_date(ts: int) -> str:
    # Los usuarios están en México; sin zoneinfo para no depender del sistema
    return time.strftime("%d/%m/%Y %H:%M", time.gmtime(ts - 6 * 3600)) + " (hora del centro)"


def _end_period(user_id: str, period_end: int) -> None:
    """Regresa al plan gratis. Condicionado a la fecha: si en medio se renovó, no toca nada."""
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=profile_key(user_id),
        UpdateExpression=("SET storageExtraGb = :zero REMOVE storagePeriodEnd, storageRenewGb, "
                          "storageNoticeFor, storageShard"),
        ConditionExpression="storagePeriodEnd = :end",
        ExpressionAttributeValues={":zero": {"N": "0"}, ":end": {"N": str(period_end)}},
    )


def shrink_to_free(user_id: str) -> list[str]:
    """Deja al usuario dentro del GB gratis. Devuelve los nombres de los mundos borrados.

    Se queda el mundo guardado más recientemente que pese 1 GB o menos; todas las
    copias y los demás mundos se borran.
    """
    for b in list_backups(user_id):
        delete_backup(user_id, b)
    worlds = sorted(list_worlds(user_id),
                    key=lambda w: (num(w, "lastSavedAt"), num(w, "createdAt")), reverse=True)
    keep = next((w for w in worlds if num(w, "sizeBytes") <= FREE_BYTES), None)
    deleted = []
    for w in worlds:
        if w is keep:
            continue
        delete_world_data(user_id, txt(w, "sk").removeprefix("WORLD#"))
        deleted.append(txt(w, "name"))
    return deleted


def process_user(user_id: str, now: int) -> str:
    profile = get_profile(user_id)
    extra = num(profile, "storageExtraGb")
    period_end = num(profile, "storagePeriodEnd")
    if extra <= 0 or not period_end:
        # Quedó en el índice sin reserva (no debería pasar): se saca
        dynamodb.update_item(TableName=TABLE_NAME, Key=profile_key(user_id),
                             UpdateExpression="REMOVE storageShard")
        return "sin reserva"

    used = storage_used(user_id)
    gb = renew_gb(profile, used)
    cost = gb * PRICE_CENTS_PER_GB_MONTH
    balance = num(profile, "balanceCents")

    if period_end > now:
        if period_end - now > RENEW_NOTICE_SECONDS or balance >= cost:
            return "vigente"
        # Un solo aviso por periodo: storageNoticeFor guarda la fecha avisada
        try:
            dynamodb.update_item(
                TableName=TABLE_NAME, Key=profile_key(user_id),
                UpdateExpression="SET storageNoticeFor = :end",
                ConditionExpression="storagePeriodEnd = :end AND "
                                    "(attribute_not_exists(storageNoticeFor) OR storageNoticeFor <> :end)",
                ExpressionAttributeValues={":end": {"N": str(period_end)}},
            )
        except ClientError as err:
            if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return "vigente"
            raise
        send_email(user_id, "Spawn Cloud: tu almacenamiento está por vencer", (
            f"Tu almacenamiento reservado ({extra} GB extra) vence el {_fmt_date(period_end)}.\n"
            f"Renovarlo cuesta {mxn_cents(cost)} y tu saldo es {mxn_cents(balance)}.\n\n"
            "Si al vencer no alcanza el saldo, se borrarán todas tus copias de seguridad y tus "
            "mundos hasta dejar solo uno que quepa en el GB gratis. Recarga saldo, o borra "
            "mundos y copias y baja los GB a renovar, para evitarlo."
        ), cooldown=False, title="Tu almacenamiento está por vencer", icon="hourglass")
        return "avisado"

    # --- Venció ---
    if gb == 0:
        # Eligió no renovar y lo que usa ya cabe en el GB gratis
        _end_period(user_id, period_end)
        return "terminado"

    new_end = period_end + PERIOD_SECONDS
    if new_end <= now:  # la Lambda estuvo detenida más de un periodo
        new_end = now + PERIOD_SECONDS
    if balance >= cost:
        try:
            dynamodb.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": TABLE_NAME, "Key": profile_key(user_id),
                    "UpdateExpression": ("SET storageExtraGb = :gb, storagePeriodEnd = :new "
                                         "ADD balanceCents :neg REMOVE storageRenewGb, storageNoticeFor"),
                    "ConditionExpression": "storagePeriodEnd = :end AND balanceCents >= :cost",
                    "ExpressionAttributeValues": {
                        ":gb": {"N": str(gb)}, ":new": {"N": str(new_end)}, ":end": {"N": str(period_end)},
                        ":neg": {"N": str(-cost)}, ":cost": {"N": str(cost)}},
                }},
                {"Put": {"TableName": TABLE_NAME, "Item": {
                    "pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"STORAGE#{new_ulid()}"},
                    "kind": {"S": "renovacion"}, "gb": {"N": str(gb)}, "cents": {"N": str(cost)},
                    "periodEnd": {"N": str(new_end)}, "createdAt": {"N": str(now)},
                }}},
            ])
            return "renovado"
        except ClientError as err:
            if err.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            # El taxímetro gastó saldo en medio: en la siguiente vuelta se decide
            return "reintentar"

    # --- Sin saldo: limpieza ---
    srv = get_server(user_id, consistent=True)
    if srv and txt(srv, "status") != "STOPPED":
        return "pendiente (servidor encendido)"
    # Primero se borra y al final se cierra el periodo: si algo falla a la mitad,
    # la siguiente vuelta lo vuelve a intentar
    deleted = shrink_to_free(user_id)
    _end_period(user_id, period_end)
    left = storage_used(user_id)
    send_email(user_id, "Spawn Cloud: tu almacenamiento venció", (
        f"Tu almacenamiento reservado venció y tu saldo no alcanzó para renovarlo ({mxn_cents(cost)}).\n\n"
        "Se borraron todas tus copias de seguridad"
        + (f" y estos mundos: {', '.join(deleted)}." if deleted else ".")
        + f"\nAhora usas {bytes_to_gb(left)} GB del GB gratis.\n\n"
        "Puedes reservar GB de nuevo cuando quieras."
    ), cooldown=False, title="Tu almacenamiento venció", icon="box")
    logger.warning("Almacenamiento de %s vencido sin saldo: %d mundos borrados", user_id, len(deleted))
    return "limpiado"


def main(event, context):
    now = int(time.time())
    summary = {}
    for user_id in _users():
        try:
            result = process_user(user_id, now)
        except Exception:
            logger.exception("Error renovando almacenamiento de %s", user_id)
            result = "error"
        summary[result] = summary.get(result, 0) + 1
    if set(summary) - {"vigente"}:
        logger.info("Renovación de almacenamiento: %s", summary)
    return summary
