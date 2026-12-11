"""POST /recargas: genera un cobro CoDi para recargar saldo.

Body: {"amount": 150, "method": "qr" | "phone", "phoneNumber": "5512345678"}
  qr     (por defecto) responde con qrString y qrImage (PNG base64) para escanear.
         Un stream de DynamoDB manda además el QR por correo (recharge_qr_email.py).
  phone  pey manda la solicitud de cobro a la app bancaria de ese celular (CoDi).
Responde 201 con rechargeId, method, expiresAt y lo del método.

Protecciones:
- Enfriamiento de 15 s por usuario (escritura condicional en el perfil): un doble
  clic o un script no genera varios cobros pendientes.
- Con celular cualquiera podría mandar solicitudes de cobro a un número ajeno usando
  nuestra cuenta, así que: el número se guarda en el perfil y solo se puede cambiar
  una vez cada 24 h, y hay un máximo de cobros por celular al día.
"""

import json
import os
import re
import time
from decimal import Decimal, InvalidOperation

from botocore.exceptions import ClientError

from common import (
    mxn,
    PENDING_SHARD,
    PeyError,
    TABLE_NAME,
    cents_to_pesos,
    dynamodb,
    get_user_id,
    logger,
    new_ulid,
    pesos_to_cents,
    pey_request,
    recharge_key,
    response,
)

MIN_AMOUNT_MXN = Decimal(os.environ.get("MIN_AMOUNT_MXN", "10"))
MAX_AMOUNT_MXN = Decimal(os.environ.get("MAX_AMOUNT_MXN", "1000"))
EXPIRATION_SECONDS = 600  # pey exige mínimo 360
CONCEPT = "Recarga Spawn Cloud"  # pey: máximo 40 caracteres
COOLDOWN_SECONDS = 15
MAX_PHONE_CHARGES_PER_DAY = 5
PHONE_CHANGE_SECONDS = 24 * 3600
METHODS = ("qr", "phone")


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _profile_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}}


def _take_cooldown(user_id: str, now: int) -> None:
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=_profile_key(user_id),
            UpdateExpression="SET rechargeLockUntil = :until",
            ConditionExpression="attribute_not_exists(rechargeLockUntil) OR rechargeLockUntil < :now",
            ExpressionAttributeValues={":until": {"N": str(now + COOLDOWN_SECONDS)}, ":now": {"N": str(now)}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise Refused(429, "Ya estamos generando tu cobro. Espera unos segundos.") from err
        raise


def _release_cooldown(user_id: str) -> None:
    dynamodb.update_item(TableName=TABLE_NAME, Key=_profile_key(user_id),
                         UpdateExpression="REMOVE rechargeLockUntil")


def _check_phone(user_id: str, phone: str, now: int) -> None:
    """Límite diario y cambio de número (ver docstring del módulo)."""
    prof = dynamodb.get_item(TableName=TABLE_NAME, Key=_profile_key(user_id),
                             ConsistentRead=True).get("Item", {})
    saved = prof.get("codiPhone", {}).get("S")
    changed_at = int(prof.get("codiPhoneChangedAt", {}).get("N", "0"))
    if saved and saved != phone and now - changed_at < PHONE_CHANGE_SECONDS:
        raise Refused(429, f"Tu celular para cobros es el que termina en {saved[-4:]}. "
                           "Solo se puede cambiar una vez al día.")
    today = time.strftime("%Y-%m-%d", time.gmtime(now - 6 * 3600))  # día en CDMX
    try:  # mismo día: suma si no llegó al tope
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=_profile_key(user_id),
            UpdateExpression="ADD phoneChargeCount :one",
            ConditionExpression="phoneChargeDay = :d AND phoneChargeCount < :max",
            ExpressionAttributeValues={":one": {"N": "1"}, ":d": {"S": today},
                                       ":max": {"N": str(MAX_PHONE_CHARGES_PER_DAY)}},
        )
        return
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    try:  # día nuevo: reinicia el contador
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=_profile_key(user_id),
            UpdateExpression="SET phoneChargeDay = :d, phoneChargeCount = :one",
            ConditionExpression="attribute_not_exists(phoneChargeDay) OR phoneChargeDay <> :d",
            ExpressionAttributeValues={":one": {"N": "1"}, ":d": {"S": today}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise Refused(429, f"Llegaste al máximo de {MAX_PHONE_CHARGES_PER_DAY} cobros al celular por día. "
                               "Usa el pago con QR.") from err
        raise


def _save_phone(user_id: str, phone: str, now: int) -> None:
    """Guarda el celular; la fecha de cambio solo se mueve si el número es otro."""
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=_profile_key(user_id),
            UpdateExpression="SET codiPhone = :p, codiPhoneChangedAt = :now",
            ConditionExpression="attribute_not_exists(codiPhone) OR codiPhone <> :p",
            ExpressionAttributeValues={":p": {"S": phone}, ":now": {"N": str(now)}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def main(event, context):
    user_id = get_user_id(event)

    try:
        body = json.loads(event.get("body") or "{}")
        amount = Decimal(str(body.get("amount")))
    except (json.JSONDecodeError, InvalidOperation, TypeError, AttributeError):
        return response(event, 400, {"error": "Monto inválido"})

    # El rango va antes de quantize(): con Infinity, NaN o 1e30 quantize lanza
    # InvalidOperation y terminaríamos en un 500
    if not amount.is_finite() or not (MIN_AMOUNT_MXN <= amount <= MAX_AMOUNT_MXN):
        return response(event, 400, {
            "error": f"El monto debe estar entre {mxn(MIN_AMOUNT_MXN)} y {mxn(MAX_AMOUNT_MXN)}"
        })
    if amount != amount.quantize(Decimal("0.01")):
        return response(event, 400, {"error": "El monto puede tener máximo 2 decimales"})

    method = body.get("method", "qr")
    if method not in METHODS:
        return response(event, 400, {"error": "Método de pago inválido"})
    phone = ""
    if method == "phone":
        phone = re.sub(r"\D", "", str(body.get("phoneNumber", "")))
        if len(phone) == 12 and phone.startswith("52"):
            phone = phone[2:]  # +52 al inicio
        if not re.fullmatch(r"[0-9]{10}", phone):
            return response(event, 400, {"error": "Escribe tu celular a 10 dígitos, p. ej: 5512345678"})

    recharge_id = new_ulid()
    amount_cents = pesos_to_cents(amount)
    now = int(time.time())

    try:
        _take_cooldown(user_id, now)
        if method == "phone":
            try:
                _check_phone(user_id, phone, now)
            except Refused:
                _release_cooldown(user_id)
                raise
    except Refused as err:
        return response(event, err.status, {"error": err.message})

    payload = {
        "amount": float(amount),
        "concept": CONCEPT,
        "expiration": EXPIRATION_SECONDS,
        # pey la regresa en el webhook (metadata.externalMetadata)
        "metadata": {"rechargeId": recharge_id, "userId": user_id},
    }
    try:
        if method == "phone":
            res = pey_request("POST", "/codi/pn", {**payload, "phoneNumber": phone})
        else:
            res = pey_request("POST", "/codi/qr", {**payload, "generateImage": True})
    except PeyError as err:
        logger.error("Error creando cobro %s en pey: %s", method, err)
        _release_cooldown(user_id)  # un error no debe dejar al usuario esperando
        if method == "phone" and err.status in (400, 404, 422):
            return response(event, 502, {"error": "No se pudo enviar el cobro a ese celular. Revisa el número "
                                                  "y que tenga CoDi activado en la app de su banco."})
        return response(event, 502, {"error": "No se pudo crear el cobro CoDi. Intenta de nuevo."})

    # QR: el webhook lo trae como codiQrId. Celular: transactionId (el webhook lo trae igual)
    pey_ref = res["transactionId"] if method == "phone" else res["id"]
    if method == "phone":
        _save_phone(user_id, phone, now)
    extra = ({"phoneLast4": {"S": phone[-4:]}} if method == "phone"
             else {"qrImage": {"S": res["qrImage"]}} if res.get("qrImage") else {})

    dynamodb.transact_write_items(
        TransactItems=[
            {
                "Put": {
                    "TableName": TABLE_NAME,
                    "Item": {
                        **recharge_key(user_id, recharge_id),
                        "userId": {"S": user_id},
                        "amountCents": {"N": str(amount_cents)},
                        "status": {"S": "PENDING"},
                        "peyRef": {"S": pey_ref},
                        "method": {"S": method},
                        "createdAt": {"N": str(now)},
                        # No "expiresAt": es el TTL de la tabla y borraría la recarga del historial
                        "qrExpiresAt": {"N": str(now + EXPIRATION_SECONDS)},
                        **extra,
                        # La mete al PendingIndex que revisa la conciliación
                        "pendingShard": {"S": PENDING_SHARD},
                    },
                }
            },
            {   # Índice inverso: el webhook solo trae el ID de pey
                "Put": {
                    "TableName": TABLE_NAME,
                    "Item": {
                        "pk": {"S": f"REF#{pey_ref}"},
                        "sk": {"S": "RECHARGE"},
                        "rechargeId": {"S": recharge_id},
                        "userId": {"S": user_id},
                    },
                }
            },
        ]
    )

    # codiId = folio de Banxico: sirve para rastrear un cobro al celular con pey o con el banco
    logger.info("Recarga %s creada: %s centavos, %s %s, codiId %s", recharge_id, amount_cents, method, pey_ref,
                res.get("codiId", "-"))

    out = {
        "rechargeId": recharge_id,
        "status": "PENDING",
        "method": method,
        "amount": cents_to_pesos(amount_cents),
        "expiresAt": now + EXPIRATION_SECONDS,
    }
    if method == "phone":
        out["phoneLast4"] = phone[-4:]
    else:
        out.update(qrString=res.get("qrString"), qrImage=res.get("qrImage"))
    return response(event, 201, out)
