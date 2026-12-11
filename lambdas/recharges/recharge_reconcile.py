"""Conciliación de recargas (EventBridge Scheduler, cada pocos minutos).

Respaldo por si un webhook de pey no llega. Para cada recarga pendiente
consulta los pagos de su QR en pey y acredita los que falten. Pasada la
ventana sin pagos, la marca EXPIRED y la saca del PendingIndex.

Si no hay pendientes no se llama a pey. Cada acreditación hecha aquí se
loguea como WARNING "CONCILIADO", porque significa que el webhook falló.
"""

import os
import time

from boto3.dynamodb.types import TypeDeserializer

from common import (
    PENDING_INDEX,
    PENDING_SHARD,
    TABLE_NAME,
    PeyError,
    credit_payment,
    dynamodb,
    logger,
    pesos_to_cents,
    pey_request,
    recharge_key,
)

WINDOW_SECONDS = int(os.environ.get("RECONCILE_WINDOW_SECONDS", "3600"))
# Las recién creadas se dejan al webhook
MIN_AGE_SECONDS = int(os.environ.get("RECONCILE_MIN_AGE_SECONDS", "60"))
# Tope por ejecución para no pegarle de más a la API de pey
MAX_PER_RUN = int(os.environ.get("RECONCILE_MAX_PER_RUN", "50"))

_des = TypeDeserializer()


def _plain(item: dict) -> dict:
    return {k: _des.deserialize(v) for k, v in item.items()}


def _pending_recharges(now: int) -> list[dict]:
    items, start_key = [], None
    while len(items) < MAX_PER_RUN:
        kwargs = {
            "TableName": TABLE_NAME,
            "IndexName": PENDING_INDEX,
            "KeyConditionExpression": "pendingShard = :p AND createdAt <= :maxCreated",
            "ExpressionAttributeValues": {
                ":p": {"S": PENDING_SHARD},
                ":maxCreated": {"N": str(now - MIN_AGE_SECONDS)},
            },
            "ScanIndexForward": True,  # las más viejas primero
            "Limit": MAX_PER_RUN - len(items),
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        res = dynamodb.query(**kwargs)
        items += [_plain(i) for i in res.get("Items", [])]
        start_key = res.get("LastEvaluatedKey")
        if not start_key:
            break
    return items


def _qr_payments(pey_ref: str) -> list[dict]:
    res = pey_request("GET", f"/transaction/codi/qr/{pey_ref}")
    # TODO: confirmar el formato real con tráfico de pey; por ahora se toma
    # la primera lista que venga en la respuesta
    return res if isinstance(res, list) else next(
        (v for v in res.values() if isinstance(v, list)), []
    )


def _phone_payments(pey_ref: str) -> list[dict]:
    """Cobro al celular: GET /transaction/{id} -> status PENDING | PAID."""
    res = pey_request("GET", f"/transaction/{pey_ref}")
    if (res.get("status") or "").upper() != "PAID":
        return []
    return [{"id": res.get("id") or res.get("transactionId") or pey_ref, "amount": res.get("amount"),
             "status": "PAID"}]


def _expire(user_id: str, recharge_id: str, now: int) -> None:
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME,
            Key=recharge_key(user_id, recharge_id),
            UpdateExpression="SET #st = :expired, expiredAt = :now REMOVE pendingShard, qrImage",
            ConditionExpression="#st = :pending",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":expired": {"S": "EXPIRED"},
                ":pending": {"S": "PENDING"},
                ":now": {"N": str(now)},
            },
        )
    except dynamodb.exceptions.ConditionalCheckFailedException:
        pass  # se pagó entre la lectura y este update


def main(event, context):
    now = int(time.time())
    pending = _pending_recharges(now)

    if not pending:
        return {"pending": 0}

    summary = {"pending": len(pending), "credited": 0, "expired": 0, "errors": 0}

    for r in pending:
        recharge_id = r["sk"].removeprefix("RECHARGE#")
        user_id = r["userId"]
        try:
            # El PendingIndex no proyecta "method": se lee de la recarga
            method = r.get("method") or dynamodb.get_item(
                TableName=TABLE_NAME, Key=recharge_key(user_id, recharge_id),
                ProjectionExpression="#m", ExpressionAttributeNames={"#m": "method"},
            ).get("Item", {}).get("method", {}).get("S", "qr")
            payments = _phone_payments if method == "phone" else _qr_payments
            for tx in payments(r["peyRef"]):
                tx_id = tx.get("id") or tx.get("transactionId")
                if not tx_id or tx.get("amount") is None or tx.get("status", "PAID") != "PAID":
                    continue
                if credit_payment(
                    recharge_id=recharge_id,
                    user_id=user_id,
                    transaction_id=tx_id,
                    amount_cents=pesos_to_cents(tx["amount"]),
                    source="reconcile",
                ):
                    summary["credited"] += 1
                    logger.warning(
                        "CONCILIADO: pago %s de la recarga %s acreditado por la red de "
                        "seguridad (el webhook no lo había acreditado)", tx_id, recharge_id,
                    )
        except PeyError as err:
            summary["errors"] += 1
            logger.warning("No se pudo consultar pey para %s: %s", recharge_id, err)
            continue  # sin confirmar con pey no se expira
        except Exception:
            summary["errors"] += 1
            logger.exception("Error conciliando %s", recharge_id)
            continue

        if int(r["createdAt"]) + WINDOW_SECONDS < now:
            # Se relee de la tabla: el índice puede venir unos ms atrasado
            still_pending = dynamodb.get_item(
                TableName=TABLE_NAME,
                Key=recharge_key(user_id, recharge_id),
                ProjectionExpression="pendingShard",
            ).get("Item", {}).get("pendingShard")
            if still_pending:
                _expire(user_id, recharge_id, now)
                summary["expired"] += 1

    logger.info("Conciliación: %s", summary)
    return summary
