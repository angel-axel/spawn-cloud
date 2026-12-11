"""Lectura de modpacks (USER#<userId> / MODPACK#<modpackId>).

Aparte de modpacks_api porque worlds_api también los lee al crear un mundo.
"""

import json

from common import TABLE_NAME, dynamodb, is_ulid

# Pocos por usuario: cada modpack guarda hasta MAX_MODS mods y cada alta
# consulta Modrinth, así que un tope bajo evita abuso de la tabla y de la API.
# Lo comparten la API de modpacks y el agente IA (contador modpackCount del PROFILE).
MAX_MODPACKS = 5


def modpack_key(user_id: str, modpack_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"MODPACK#{modpack_id}"}}


def get_modpack(user_id: str, modpack_id) -> dict | None:
    if not isinstance(modpack_id, str) or not is_ulid(modpack_id):
        return None
    return dynamodb.get_item(TableName=TABLE_NAME, Key=modpack_key(user_id, modpack_id),
                             ConsistentRead=True).get("Item")


def modpack_mods(item: dict) -> list[dict]:
    return json.loads(item.get("modsJson", {}).get("S", "[]"))


def list_modpacks(user_id: str) -> list[dict]:
    items, start = [], None
    while True:
        kw = {"TableName": TABLE_NAME, "ConsistentRead": True,
              "KeyConditionExpression": "pk = :pk AND begins_with(sk, :p)",
              "ExpressionAttributeValues": {":pk": {"S": f"USER#{user_id}"}, ":p": {"S": "MODPACK#"}}}
        if start:
            kw["ExclusiveStartKey"] = start
        res = dynamodb.query(**kw)
        items += res.get("Items", [])
        start = res.get("LastEvaluatedKey")
        if not start:
            return items
