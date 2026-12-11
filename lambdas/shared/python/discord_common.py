"""Vínculo entre una cuenta de Discord y una cuenta de Spawn Cloud.

Registros en la tabla:

    DISCORD#<discordUserId>  LINK   discordUserId -> userId (y el nombre para mostrarlo)
    DISCORDCODE#<código>     LINK   código de un solo uso, vence en 10 min (TTL expiresAt)
    USER#<userId>            PROFILE  discordId, discordName

Flujo: el usuario, con sesión en la página, genera un código; en Discord escribe
/vincular código. Así se prueba que la misma persona controla las dos cuentas
sin pedirle contraseña al bot. Una cuenta de Discord se vincula a una sola de
Spawn Cloud y viceversa.
"""

import secrets
import time

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger

CODE_SECONDS = 10 * 60
CODE_LENGTH = 8
# Sin 0/O ni 1/I/L: se copian a mano desde la página
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class LinkError(Exception):
    """Error para mostrarle al usuario tal cual."""


def link_key(discord_id: str) -> dict:
    return {"pk": {"S": f"DISCORD#{discord_id}"}, "sk": {"S": "LINK"}}


def code_key(code: str) -> dict:
    return {"pk": {"S": f"DISCORDCODE#{code}"}, "sk": {"S": "LINK"}}


def profile_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}}


def normalize_code(text: str) -> str:
    # Acepta "abcd-efgh", "ABCD EFGH"…
    return "".join(ch for ch in str(text).upper() if ch.isalnum())


def create_code(user_id: str) -> dict:
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires = int(time.time()) + CODE_SECONDS
    dynamodb.put_item(
        TableName=TABLE_NAME,
        Item={**code_key(code), "userId": {"S": user_id}, "expiresAt": {"N": str(expires)}},
        ConditionExpression="attribute_not_exists(pk)",  # 31^8 combinaciones: chocar es casi imposible
    )
    return {"code": f"{code[:4]}-{code[4:]}", "expiresAt": expires}


def user_for_discord(discord_id: str) -> str | None:
    item = dynamodb.get_item(TableName=TABLE_NAME, Key=link_key(discord_id), ConsistentRead=True).get("Item")
    return item["userId"]["S"] if item else None


def get_link(user_id: str) -> dict | None:
    """{"discordId", "discordName"} si la cuenta tiene Discord vinculado."""
    prof = dynamodb.get_item(TableName=TABLE_NAME, Key=profile_key(user_id), ConsistentRead=True).get("Item", {})
    if "discordId" not in prof:
        return None
    return {"discordId": prof["discordId"]["S"], "discordName": prof.get("discordName", {}).get("S", "")}


def link(discord_id: str, discord_name: str, code_text: str) -> str:
    """Canjea el código y vincula. Devuelve el userId; LinkError si no se puede."""
    code = normalize_code(code_text)
    if len(code) != CODE_LENGTH:
        raise LinkError("Ese código no es válido. Genera uno nuevo en la página.")
    now = int(time.time())
    item = dynamodb.get_item(TableName=TABLE_NAME, Key=code_key(code), ConsistentRead=True).get("Item")
    # El TTL de DynamoDB borra tarde: la caducidad se revisa aquí
    if not item or int(item["expiresAt"]["N"]) <= now:
        raise LinkError("Ese código no existe o ya venció. Genera uno nuevo en la página.")
    user_id = item["userId"]["S"]

    current = user_for_discord(discord_id)
    if current == user_id:
        dynamodb.delete_item(TableName=TABLE_NAME, Key=code_key(code))
        return user_id
    if current:
        raise LinkError("Esta cuenta de Discord ya está vinculada a otra cuenta de Spawn Cloud. "
                        "Usa /desvincular primero.")

    old = get_link(user_id)
    items = [
        # Un solo uso: si dos /vincular llegan juntos, solo uno borra el código
        {"Delete": {"TableName": TABLE_NAME, "Key": code_key(code),
                    "ConditionExpression": "attribute_exists(pk) AND expiresAt > :now",
                    "ExpressionAttributeValues": {":now": {"N": str(now)}}}},
        {"Put": {"TableName": TABLE_NAME,
                 "Item": {**link_key(discord_id), "userId": {"S": user_id}, "linkedAt": {"N": str(now)}},
                 "ConditionExpression": "attribute_not_exists(pk)"}},
        {"Update": {"TableName": TABLE_NAME, "Key": profile_key(user_id),
                    "UpdateExpression": "SET discordId = :d, discordName = :n",
                    "ExpressionAttributeValues": {":d": {"S": discord_id}, ":n": {"S": discord_name[:64]}}}},
    ]
    if old:
        # La cuenta ya tenía otro Discord: el nuevo lo reemplaza
        items.append({"Delete": {"TableName": TABLE_NAME, "Key": link_key(old["discordId"]),
                                 "ConditionExpression": "userId = :u",
                                 "ExpressionAttributeValues": {":u": {"S": user_id}}}})
    try:
        dynamodb.transact_write_items(TransactItems=items)
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            raise LinkError("No se pudo vincular. Genera un código nuevo e intenta otra vez.") from err
        raise
    logger.info("Discord %s vinculado a %s", discord_id, user_id)
    return user_id


def unlink(user_id: str) -> bool:
    """Quita el vínculo de la cuenta. False si no tenía."""
    current = get_link(user_id)
    if not current:
        return False
    try:
        dynamodb.transact_write_items(TransactItems=[
            {"Delete": {"TableName": TABLE_NAME, "Key": link_key(current["discordId"]),
                        "ConditionExpression": "userId = :u",
                        "ExpressionAttributeValues": {":u": {"S": user_id}}}},
            {"Update": {"TableName": TABLE_NAME, "Key": profile_key(user_id),
                        "UpdateExpression": "REMOVE discordId, discordName",
                        "ConditionExpression": "discordId = :d",
                        "ExpressionAttributeValues": {":d": {"S": current["discordId"]}}}},
        ])
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            return False  # otro desvincular ganó
        raise
    logger.info("Discord desvinculado de %s", user_id)
    return True
