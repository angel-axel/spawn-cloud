"""POST /webhooks/pey: notificación de pago de pey.

Ruta pública; la autenticación es la firma (Standard Webhooks).
Se procesan codi.qr.payment_received (QR) y codi.pn.payment_received (cobro al celular).

  firma inválida        -> 401
  pago ya acreditado    -> 200 (idempotente)
  recarga desconocida   -> 200 + log de error (si respondemos error, pey
                           reintenta algo que nunca va a funcionar)
"""

import json

from common import (
    InvalidSignature,
    credit_payment,
    find_recharge_by_ref,
    get_pey_secret,
    logger,
    pesos_to_cents,
    raw_body,
    verify_webhook,
)


def _reply(status: int, body: dict) -> dict:
    # Sin CORS: esto lo llama el servidor de pey, no un navegador
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body)}


def main(event, context):
    body = raw_body(event)
    headers = event.get("headers") or {}

    # La firma se calcula sobre el body crudo; no parsear antes
    try:
        verify_webhook(headers, body, get_pey_secret()["webhookSecret"])
    except InvalidSignature as err:
        logger.warning("Webhook rechazado: %s", err)
        return _reply(401, {"error": "firma inválida"})

    data = json.loads(body)
    event_type = data.get("type")
    logger.info("Webhook recibido: %s", json.dumps(data))

    if event_type not in ("codi.qr.payment_received", "codi.pn.payment_received"):
        return _reply(200, {"ignored": event_type})

    transaction_id = data["transactionId"]
    amount_cents = pesos_to_cents(data["amount"])

    # Primero por el ID del QR; si no, por la metadata que mandamos al crearlo
    # QR: el ID del QR. Celular: el transactionId que devolvió /codi/pn al crearlo
    pey_ref = data.get("codiQrId") if event_type == "codi.qr.payment_received" else transaction_id
    recharge = find_recharge_by_ref(pey_ref) if pey_ref else None
    if recharge is None:
        ext = (data.get("metadata") or {}).get("externalMetadata") or {}
        if ext.get("rechargeId") and ext.get("userId"):
            recharge = {"rechargeId": ext["rechargeId"], "userId": ext["userId"]}

    if recharge is None:
        logger.error("Pago %s sin recarga asociada (ref %s)", transaction_id, pey_ref)
        return _reply(200, {"warning": "recarga no encontrada"})

    credited = credit_payment(
        recharge_id=recharge["rechargeId"],
        user_id=recharge["userId"],
        transaction_id=transaction_id,
        amount_cents=amount_cents,
        source="webhook",
    )
    return _reply(200, {"credited": credited})
