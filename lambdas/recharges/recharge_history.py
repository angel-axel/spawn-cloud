"""GET /recargas: historial de recargas del usuario, paginado.

Query string: ?limit=20 (1-50) &nextToken=...
Es un solo Query (pk = USER#<id>, sk empieza con RECHARGE#). Como el sk lleva
un ULID, el orden por sk ya es el orden por fecha.
"""

import base64
import json
import time

from common import (
    TABLE_NAME,
    cents_to_pesos,
    charge_expires_at,
    dynamodb,
    get_user_id,
    is_ulid,
    response,
)

DEFAULT_LIMIT = 20
MAX_LIMIT = 50


def _encode_token(last_key: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()


def _decode_token(token: str, user_id: str) -> dict | None:
    """Devuelve la ExclusiveStartKey o None si el token no es válido.

    El token viene del cliente, así que se valida que apunte a una recarga
    del mismo usuario y que no traiga llaves extra.
    """
    try:
        key = json.loads(base64.urlsafe_b64decode(token.encode()))
        if (
            key.get("pk") == {"S": f"USER#{user_id}"}
            and key.get("sk", {}).get("S", "").startswith("RECHARGE#")
            and is_ulid(key["sk"]["S"].removeprefix("RECHARGE#"))
            and set(key) == {"pk", "sk"}
        ):
            return key
    except (ValueError, KeyError, AttributeError, TypeError):
        pass
    return None


def main(event, context):
    user_id = get_user_id(event)
    params = event.get("queryStringParameters") or {}

    try:
        limit = min(max(int(params.get("limit", DEFAULT_LIMIT)), 1), MAX_LIMIT)
    except ValueError:
        return response(event, 400, {"error": "limit debe ser un número"})

    query = {
        "TableName": TABLE_NAME,
        "KeyConditionExpression": "pk = :pk AND begins_with(sk, :prefix)",
        "ExpressionAttributeValues": {
            ":pk": {"S": f"USER#{user_id}"},
            ":prefix": {"S": "RECHARGE#"},
        },
        "ScanIndexForward": False,  # más recientes primero
        "Limit": limit,
        "ProjectionExpression": "sk, amountCents, #st, createdAt, paidAt, expiresAt, qrExpiresAt, #m",
        "ExpressionAttributeNames": {"#st": "status", "#m": "method"},
    }

    if params.get("nextToken"):
        start_key = _decode_token(params["nextToken"], user_id)
        if start_key is None:
            return response(event, 400, {"error": "nextToken inválido"})
        query["ExclusiveStartKey"] = start_key

    res = dynamodb.query(**query)
    now = time.time()

    items = []
    for it in res.get("Items", []):
        status = it["status"]["S"]
        if status == "PENDING" and now > charge_expires_at(it):
            status = "EXPIRED"  # igual que en recharge_status: no se persiste
        items.append({
            "rechargeId": it["sk"]["S"].removeprefix("RECHARGE#"),
            "amount": cents_to_pesos(int(it["amountCents"]["N"])),
            "status": status,
            "createdAt": int(it["createdAt"]["N"]),
            "paidAt": int(it["paidAt"]["N"]) if "paidAt" in it else None,
            "method": it.get("method", {}).get("S", "qr"),
        })

    last_key = res.get("LastEvaluatedKey")
    return response(event, 200, {
        "items": items,
        "nextToken": _encode_token(last_key) if last_key else None,
    })
