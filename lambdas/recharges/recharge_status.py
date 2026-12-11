"""GET /recargas/{id}: estado de una recarga (la página hace polling aquí).

Solo lee DynamoDB, nunca llama a pey. El paso a PAID lo hacen el webhook
o, si este se pierde, la conciliación programada.
"""

import time

from common import (
    cents_to_pesos,
    charge_expires_at,
    get_balance_cents,
    get_recharge,
    get_user_id,
    is_ulid,
    response,
)


def main(event, context):
    user_id = get_user_id(event)
    recharge_id = (event.get("pathParameters") or {}).get("id", "")

    if not is_ulid(recharge_id):
        return response(event, 404, {"error": "Recarga no encontrada"})

    item = get_recharge(user_id, recharge_id)
    if not item or item["userId"]["S"] != user_id:  # la llave ya lo garantiza; por si acaso
        return response(event, 404, {"error": "Recarga no encontrada"})

    status = item["status"]["S"]
    expires_at = charge_expires_at(item)

    # Solo se reporta como EXPIRED, no se guarda: si el pago llega tarde
    # todavía se puede acreditar
    if status == "PENDING" and time.time() > expires_at:
        status = "EXPIRED"

    return response(event, 200, {
        "rechargeId": recharge_id,
        "status": status,
        "amount": cents_to_pesos(int(item["amountCents"]["N"])),
        "balance": cents_to_pesos(get_balance_cents(user_id)),
        "expiresAt": expires_at,
        "method": item.get("method", {}).get("S", "qr"),
        # Si la página se recarga con un cobro pendiente, puede volver a mostrar el QR
        "qrImage": item["qrImage"]["S"] if status == "PENDING" and "qrImage" in item else None,
        "phoneLast4": item.get("phoneLast4", {}).get("S"),
    })
