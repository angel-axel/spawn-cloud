"""GET /saldo: {"balance": 123.45, "codiPhone": "5512345678" | null}

codiPhone es el celular que el usuario usó para cobros CoDi (para prellenar el campo).
"""

from common import TABLE_NAME, cents_to_pesos, dynamodb, get_user_id, response


def main(event, context):
    user_id = get_user_id(event)
    item = dynamodb.get_item(TableName=TABLE_NAME, Key={"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
                             ProjectionExpression="balanceCents, codiPhone").get("Item", {})
    return response(event, 200, {
        "balance": cents_to_pesos(int(item.get("balanceCents", {}).get("N", "0"))),
        "codiPhone": item.get("codiPhone", {}).get("S"),
    })
