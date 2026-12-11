"""Lectura de plantillas de configuración (USER#<userId> / TEMPLATE#<templateId>).

Aparte de templates_api porque server_start también las necesita.
"""

import json

from common import TABLE_NAME, dynamodb, is_ulid


def template_key(user_id: str, template_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"TEMPLATE#{template_id}"}}


def get_template(user_id: str, template_id: str) -> dict | None:
    if not isinstance(template_id, str) or not is_ulid(template_id):
        return None
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=template_key(user_id, template_id),
                            ConsistentRead=True)
    return res.get("Item")


def template_settings(item: dict) -> dict:
    return json.loads(item.get("settingsJson", {}).get("S", "{}"))


def list_templates(user_id: str) -> list[dict]:
    items, start = [], None
    while True:
        kw = {"TableName": TABLE_NAME, "ConsistentRead": True,
              "KeyConditionExpression": "pk = :pk AND begins_with(sk, :p)",
              "ExpressionAttributeValues": {":pk": {"S": f"USER#{user_id}"}, ":p": {"S": "TEMPLATE#"}}}
        if start:
            kw["ExclusiveStartKey"] = start
        res = dynamodb.query(**kw)
        items += res.get("Items", [])
        start = res.get("LastEvaluatedKey")
        if not start:
            return items
