"""/plantillas: plantillas de configuración de Minecraft del usuario.

    GET    /plantillas                lista + esquema para el formulario
    POST   /plantillas                {"name", "settings"}
    PUT    /plantillas/{templateId}   reemplaza la plantilla completa
    DELETE /plantillas/{templateId}

Registro: USER#<userId> / TEMPLATE#<templateId> con name y settingsJson
(solo lo que difiere del default). Se elige una al encender y no está ligada
a ningún mundo. El acceso a la tabla está en templates_common (también lo usa server_start).
"""

import json
import re
import time

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, get_user_id, new_ulid, response, route_key
from minecraft_settings import SettingsError, effective, public_schema
from minecraft_settings import validate as validate_settings
from templates_common import get_template, list_templates, template_key, template_settings

MAX_TEMPLATES = 10
NAME_RE = re.compile(r"^[\w áéíóúÁÉÍÓÚñÑüÜ'.,()-]{1,40}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _public(item: dict) -> dict:
    custom = template_settings(item)
    return {
        "templateId": item["sk"]["S"].removeprefix("TEMPLATE#"),
        "name": item["name"]["S"],
        "settings": effective(custom),     # con defaults, para pintar el formulario
        "customSettings": custom,
        "updatedAt": int(item.get("updatedAt", {}).get("N", "0")),
    }


def _body(event) -> dict:
    try:
        data = json.loads(event.get("body") or "")
    except (json.JSONDecodeError, TypeError) as err:
        raise ApiError(400, "El body debe ser JSON válido") from err
    if not isinstance(data, dict):
        raise ApiError(400, "El body debe ser un objeto JSON")
    return data


def _parse(body: dict) -> tuple[str, dict]:
    # name y settings son obligatorios; se juntan todos los errores en uno
    errors = [f"Falta el campo obligatorio: {f}" for f in ("name", "settings")
              if f not in body or body[f] is None]
    if errors:
        raise ApiError(400, "; ".join(errors))
    name = body["name"]
    if not isinstance(name, str) or not NAME_RE.match(name.strip()):
        errors.append("name inválido (1 a 40 letras, números o espacios)")
    try:
        settings = validate_settings(body["settings"])
    except SettingsError as err:
        errors += err.errors
        settings = {}
    if errors:
        raise ApiError(400, "; ".join(errors))
    return name.strip(), settings


def list_all(user_id: str) -> dict:
    return {"templates": [_public(t) for t in list_templates(user_id)],
            "schema": public_schema(), "maxTemplates": MAX_TEMPLATES}


def create(user_id: str, body: dict) -> dict:
    name, settings = _parse(body)
    # No es atómico con dos POST simultáneos, pero pasarse por una no importa
    if len(list_templates(user_id)) >= MAX_TEMPLATES:
        raise ApiError(409, f"Máximo {MAX_TEMPLATES} plantillas. Borra una para crear otra.")
    template_id, now = new_ulid(), str(int(time.time()))
    item = {**template_key(user_id, template_id), "name": {"S": name},
            "settingsJson": {"S": json.dumps(settings, ensure_ascii=False)},
            "createdAt": {"N": now}, "updatedAt": {"N": now}}
    dynamodb.put_item(TableName=TABLE_NAME, Item=item)
    return _public(item)


def replace(user_id: str, template_id: str, body: dict) -> dict:
    if not get_template(user_id, template_id):
        raise ApiError(404, "Plantilla no encontrada")
    name, settings = _parse(body)
    res = dynamodb.update_item(
        TableName=TABLE_NAME, Key=template_key(user_id, template_id),
        UpdateExpression="SET #n = :n, settingsJson = :s, updatedAt = :t",
        ConditionExpression="attribute_exists(pk)",  # por si la borraron entre la lectura y aquí
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":n": {"S": name},
                                   ":s": {"S": json.dumps(settings, ensure_ascii=False)},
                                   ":t": {"N": str(int(time.time()))}},
        ReturnValues="ALL_NEW",
    )
    return {**_public(res["Attributes"]),
            "message": "Guardada. Se aplica la próxima vez que enciendas un servidor con ella."}


def delete(user_id: str, template_id: str) -> dict:
    # Un servidor encendido con esta plantilla no se ve afectado: ya tiene su copia
    if not get_template(user_id, template_id):
        raise ApiError(404, "Plantilla no encontrada")
    dynamodb.delete_item(TableName=TABLE_NAME, Key=template_key(user_id, template_id))
    return {"ok": True}


ROUTES = {
    "GET /plantillas": lambda u, e, p: list_all(u),
    "POST /plantillas": lambda u, e, p: create(u, _body(e)),
    "PUT /plantillas/{templateId}": lambda u, e, p: replace(u, p["templateId"], _body(e)),
    "DELETE /plantillas/{templateId}": lambda u, e, p: delete(u, p["templateId"]),
}


def main(event, context):
    user_id = get_user_id(event)
    handler = ROUTES.get(route_key(event))
    if not handler:
        return response(event, 404, {"error": "Ruta no encontrada"})
    try:
        status = 201 if route_key(event).startswith("POST ") else 200
        return response(event, status, handler(user_id, event, event.get("pathParameters") or {}))
    except ApiError as err:
        return response(event, err.status, {"error": err.message})
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return response(event, 404, {"error": "Plantilla no encontrada"})
        raise
