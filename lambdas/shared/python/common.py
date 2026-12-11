"""Utilidades compartidas: tabla, pey, respuestas HTTP y acreditación de pagos.

Modelo de datos (single table, pk/sk):

    USER#<userId>           PROFILE              saldo (balanceCents)
    USER#<userId>           RECHARGE#<ULID>      recarga; pendingShard mientras no se paga
    REF#<peyRef>            RECHARGE             peyRef -> (userId, rechargeId)
    PAYMENT#<transactionId> PAYMENT              pago acreditado (candado de idempotencia)

PendingIndex es un GSI disperso (pendingShard, createdAt): solo tiene las
recargas pendientes. Al pagarse o expirar se quita pendingShard y salen solas.

PAYMENT# va fuera del usuario a propósito: un transactionId se acredita una
sola vez en todo el sistema.

Todo el dinero se maneja en centavos (int).
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.request
from decimal import ROUND_HALF_UP, Decimal

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TABLE_NAME = os.environ["TABLE_NAME"]
PEY_SECRET_NAME = os.environ["PEY_SECRET_NAME"]
PEY_API_URL = os.environ.get("PEY_API_URL", "https://api.pey.mx")
PENDING_INDEX = "PendingIndex"
PENDING_SHARD = "PENDING"

dynamodb = boto3.client("dynamodb")
secrets_client = boto3.client("secretsmanager")

_secret_cache = {"value": None, "loaded_at": 0}


# --- Secretos ---------------------------------------------------------------

def get_pey_secret() -> dict:
    """{"apiKey": ..., "webhookSecret": "whsec_..."} con caché de 5 min."""
    now = time.time()
    if _secret_cache["value"] is None or now - _secret_cache["loaded_at"] > 300:
        raw = secrets_client.get_secret_value(SecretId=PEY_SECRET_NAME)["SecretString"]
        _secret_cache["value"] = json.loads(raw)
        _secret_cache["loaded_at"] = now
    return _secret_cache["value"]


# --- IDs y llaves -----------------------------------------------------------

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid() -> str:
    """ULID (48 bits de timestamp en ms + 80 aleatorios), ordenable por fecha."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(secrets.token_bytes(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def is_ulid(value: str) -> bool:
    return len(value) == 26 and all(c in _CROCKFORD for c in value)


def recharge_key(user_id: str, recharge_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"RECHARGE#{recharge_id}"}}


# --- Dinero -----------------------------------------------------------------

def pesos_to_cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_pesos(cents: int) -> float:
    return float(Decimal(cents) / 100)


def mxn(pesos) -> str:
    """Dinero para mostrar, siempre igual que en la página: $1,000.00MXN."""
    return f"${Decimal(str(pesos)):,.2f}MXN"


def mxn_cents(cents: int) -> str:
    return mxn(Decimal(cents) / 100)


# --- HTTP -------------------------------------------------------------------

# HTTP API con payload 2.0. CORS lo pone API Gateway (si la Lambda mandara
# Access-Control-* se ignorarían), por eso aquí no van.

def response(event, status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def claims(event) -> dict:
    # El authorizer JWT ya validó firma, emisor, audiencia y expiración del token
    return event["requestContext"]["authorizer"]["jwt"]["claims"]


def get_user_id(event) -> str:
    # sub es el ID estable del usuario en Cognito
    return claims(event)["sub"]


def route_key(event) -> str:
    # Ej. "PUT /plantillas/{templateId}": así se enruta en las Lambdas con varias rutas
    return event.get("routeKey", "")


def raw_body(event) -> str:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    return body


# --- API de pey -------------------------------------------------------------

class PeyError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"pey respondió {status}: {body}")
        self.status = status
        self.body = body


def pey_request(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{PEY_API_URL}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {get_pey_secret()['apiKey']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as err:
        raise PeyError(err.code, err.read().decode(errors="replace")) from err


# --- Webhooks (Standard Webhooks) -------------------------------------------

WEBHOOK_TOLERANCE_SECONDS = 5 * 60


class InvalidSignature(Exception):
    pass


def verify_webhook(headers: dict, raw_body: str, secret: str) -> None:
    """Valida la firma de pey; lanza InvalidSignature si no cuadra.

    firma = base64(HMAC-SHA256(secreto, "{webhook-id}.{webhook-timestamp}.{body}"))
    El header puede traer varias firmas ("v1,aaa v1,bbb") durante una rotación.
    """
    h = {k.lower(): v for k, v in headers.items()}
    msg_id = h.get("webhook-id")
    timestamp = h.get("webhook-timestamp")
    signatures = h.get("webhook-signature")
    if not (msg_id and timestamp and signatures):
        raise InvalidSignature("Faltan headers de la firma")

    try:
        ts = int(timestamp)
    except ValueError as err:
        raise InvalidSignature("Timestamp inválido") from err
    # Evita que alguien reenvíe un webhook viejo capturado
    if abs(time.time() - ts) > WEBHOOK_TOLERANCE_SECONDS:
        raise InvalidSignature("Timestamp fuera de tolerancia (posible reenvío)")

    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{msg_id}.{timestamp}.{raw_body}".encode()
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()

    for item in signatures.split(" "):
        version, _, sig = item.partition(",")
        # compare_digest: comparación en tiempo constante
        if version == "v1" and hmac.compare_digest(sig, expected):
            return
    raise InvalidSignature("Firma no coincide")


# --- Acreditación -----------------------------------------------------------

def credit_payment(*, recharge_id: str, user_id: str, transaction_id: str,
                   amount_cents: int, source: str) -> bool:
    """Suma el pago al saldo. Idempotente por transactionId.

    Devuelve False si ese pago ya se había acreditado (webhook repetido,
    o webhook y conciliación al mismo tiempo).
    """
    now = int(time.time())
    try:
        dynamodb.transact_write_items(
            TransactItems=[
                {   # Candado: si PAYMENT# ya existe, se cancela toda la transacción
                    "Put": {
                        "TableName": TABLE_NAME,
                        "Item": {
                            "pk": {"S": f"PAYMENT#{transaction_id}"},
                            "sk": {"S": "PAYMENT"},
                            "rechargeId": {"S": recharge_id},
                            "userId": {"S": user_id},
                            "amountCents": {"N": str(amount_cents)},
                            "source": {"S": source},
                            "createdAt": {"N": str(now)},
                        },
                        "ConditionExpression": "attribute_not_exists(pk)",
                    }
                },
                {   # ADD crea el perfil si es la primera recarga
                    "Update": {
                        "TableName": TABLE_NAME,
                        "Key": {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
                        "UpdateExpression": "ADD balanceCents :amt SET updatedAt = :now",
                        "ExpressionAttributeValues": {
                            ":amt": {"N": str(amount_cents)},
                            ":now": {"N": str(now)},
                        },
                    }
                },
                {   # Quitar pendingShard la saca del PendingIndex
                    "Update": {
                        "TableName": TABLE_NAME,
                        "Key": recharge_key(user_id, recharge_id),
                        "UpdateExpression": (
                            "SET #st = :paid, paidAt = :now, transactionId = :tx "
                            "ADD paidCents :amt REMOVE pendingShard, qrImage"
                        ),
                        "ConditionExpression": "attribute_exists(pk)",
                        "ExpressionAttributeNames": {"#st": "status"},
                        "ExpressionAttributeValues": {
                            ":paid": {"S": "PAID"},
                            ":now": {"N": str(now)},
                            ":tx": {"S": transaction_id},
                            ":amt": {"N": str(amount_cents)},
                        },
                    }
                },
            ]
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            reasons = err.response.get("CancellationReasons", [])
            # reasons[0] corresponde al Put del candado
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                logger.info("Pago %s ya acreditado, se ignora", transaction_id)
                return False
        raise

    logger.info("Acreditados %s centavos a %s (recarga %s, tx %s, vía %s)",
                amount_cents, user_id, recharge_id, transaction_id, source)
    return True


def find_recharge_by_ref(pey_ref: str) -> dict | None:
    res = dynamodb.get_item(
        TableName=TABLE_NAME,
        Key={"pk": {"S": f"REF#{pey_ref}"}, "sk": {"S": "RECHARGE"}},
    )
    item = res.get("Item")
    if not item:
        return None
    return {"rechargeId": item["rechargeId"]["S"], "userId": item["userId"]["S"]}


def charge_expires_at(item: dict) -> int:
    """Cuándo vence el cobro CoDi de una recarga.

    Se guarda como qrExpiresAt. Las recargas viejas usaban expiresAt, pero ese es el
    atributo TTL de la tabla: DynamoDB las borraba días después y desaparecían del
    historial (aunque estuvieran pagadas).
    """
    for name in ("qrExpiresAt", "expiresAt"):
        if name in item:
            return int(item[name]["N"])
    return 0


def get_recharge(user_id: str, recharge_id: str) -> dict | None:
    # La llave incluye al usuario: no hay forma de leer la recarga de otro
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=recharge_key(user_id, recharge_id))
    return res.get("Item")


def get_balance_cents(user_id: str) -> int:
    res = dynamodb.get_item(
        TableName=TABLE_NAME,
        Key={"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
        ProjectionExpression="balanceCents",
    )
    return int(res.get("Item", {}).get("balanceCents", {}).get("N", "0"))
