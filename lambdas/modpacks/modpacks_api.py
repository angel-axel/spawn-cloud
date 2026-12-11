"""/modpacks: listas de mods de Forge que el usuario arma una vez y reutiliza.

    GET    /modpacks                              lista
    POST   /modpacks                              crea   {"name", "version"}
    PATCH  /modpacks/{modpackId}                  renombra {"name"}
    DELETE /modpacks/{modpackId}
    POST   /modpacks/{modpackId}/mods             agrega un mod {"projectId"} (+ dependencias)
    DELETE /modpacks/{modpackId}/mods/{projectId}
    GET    /modpacks/{modpackId}/descargar    archivo .mrpack para el launcher del jugador

Registro: USER#<userId> / MODPACK#<modpackId> con name, gameVersion y modsJson.
El contador modpackCount del PROFILE se mueve en la misma transacción que el
alta o la baja, así que ni con peticiones simultáneas se pasa del tope.
Un modpack se usa al crear un mundo Forge: el mundo recibe una copia de sus mods,
así que editar el modpack después no cambia (ni rompe) los mundos ya creados.
La búsqueda de mods es la misma de los mundos: GET /mods/buscar?version=&q=
"""

import json
import re
import time

from botocore.exceptions import ClientError

import modding
from common import TABLE_NAME, dynamodb, get_user_id, new_ulid, response, route_key
from modpacks_common import MAX_MODPACKS, get_modpack, list_modpacks, modpack_key, modpack_mods
NAME_RE = re.compile(r"^[\w áéíóúÁÉÍÓÚñÑüÜ'.,()+&-]{1,40}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _body(event) -> dict:
    try:
        data = json.loads(event.get("body") or "")
    except (json.JSONDecodeError, TypeError) as err:
        raise ApiError(400, "El body debe ser JSON válido") from err
    if not isinstance(data, dict):
        raise ApiError(400, "El body debe ser un objeto JSON")
    return data


def _name(body: dict) -> str:
    name = body.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name.strip()):
        raise ApiError(400, "Nombre inválido (1 a 40 letras, números o espacios)")
    return name.strip()


def _profile_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}}


def _pack_or_404(user_id: str, modpack_id: str) -> dict:
    pack = get_modpack(user_id, modpack_id)
    if not pack:
        raise ApiError(404, "Modpack no encontrado")
    return pack


def _public(item: dict) -> dict:
    return {
        "modpackId": item["sk"]["S"].removeprefix("MODPACK#"),
        "name": item["name"]["S"],
        "gameVersion": item["gameVersion"]["S"],
        "mods": modding.public(modpack_mods(item)),
        "updatedAt": int(item.get("updatedAt", {}).get("N", "0")),
        # Si lo armó el agente IA: la página muestra la etiqueta y lo que pidió el usuario
        "aiPrompt": item.get("aiPrompt", {}).get("S"),
    }


def _save_mods(user_id: str, modpack_id: str, pack: dict, mods: list[dict]) -> None:
    # Condición sobre la lista anterior: dos cambios al mismo tiempo no se pisan
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=modpack_key(user_id, modpack_id),
        UpdateExpression="SET modsJson = :new, updatedAt = :t",
        ConditionExpression="modsJson = :old",
        ExpressionAttributeValues={":new": {"S": json.dumps(mods, ensure_ascii=False)},
                                   ":old": pack["modsJson"], ":t": {"N": str(int(time.time()))}},
    )


def list_all(user_id: str) -> dict:
    return {"modpacks": [_public(p) for p in list_modpacks(user_id)],
            "versions": modding.forge_versions(), "maxModpacks": MAX_MODPACKS, "maxMods": modding.MAX_MODS}


def create(user_id: str, body: dict) -> dict:
    name = _name(body)
    version = body.get("version")
    if not isinstance(version, str) or version not in modding.forge_versions():
        raise ApiError(400, "Elige una versión de Minecraft con Forge (1.17 o más nueva)")
    now = str(int(time.time()))
    item = {**modpack_key(user_id, new_ulid()), "name": {"S": name}, "gameVersion": {"S": version},
            "modsJson": {"S": "[]"}, "createdAt": {"N": now}, "updatedAt": {"N": now}}
    try:
        dynamodb.transact_write_items(TransactItems=[
            {"Update": {
                "TableName": TABLE_NAME, "Key": _profile_key(user_id),
                "UpdateExpression": "ADD modpackCount :one",
                "ConditionExpression": "attribute_not_exists(modpackCount) OR modpackCount < :max",
                "ExpressionAttributeValues": {":one": {"N": "1"}, ":max": {"N": str(MAX_MODPACKS)}},
            }},
            {"Put": {"TableName": TABLE_NAME, "Item": item,
                     "ConditionExpression": "attribute_not_exists(pk)"}},
        ])
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            raise ApiError(409, f"Máximo {MAX_MODPACKS} modpacks. Borra uno para crear otro.") from err
        raise
    return _public(item)


def rename(user_id: str, modpack_id: str, body: dict) -> dict:
    _pack_or_404(user_id, modpack_id)
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=modpack_key(user_id, modpack_id),
        UpdateExpression="SET #n = :n, updatedAt = :t", ConditionExpression="attribute_exists(pk)",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":n": {"S": _name(body)}, ":t": {"N": str(int(time.time()))}},
    )
    return {"ok": True}


def delete(user_id: str, modpack_id: str) -> dict:
    # Los mundos creados con este modpack conservan su copia de los mods
    _pack_or_404(user_id, modpack_id)
    try:
        dynamodb.transact_write_items(TransactItems=[
            {"Delete": {"TableName": TABLE_NAME, "Key": modpack_key(user_id, modpack_id),
                        "ConditionExpression": "attribute_exists(pk)"}},
            {"Update": {"TableName": TABLE_NAME, "Key": _profile_key(user_id),
                        "UpdateExpression": "ADD modpackCount :minus",
                        "ConditionExpression": "modpackCount > :zero",
                        "ExpressionAttributeValues": {":minus": {"N": "-1"}, ":zero": {"N": "0"}}}},
        ])
    except ClientError as err:
        if err.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        # Otra petición lo borró primero: ya no existe y el contador ya bajó
        raise ApiError(404, "Modpack no encontrado") from err
    return {"ok": True}


def add_mod(user_id: str, modpack_id: str, body: dict) -> dict:
    pack = _pack_or_404(user_id, modpack_id)
    mods = modpack_mods(pack)
    added = modding.resolve(str(body.get("projectId") or ""), pack["gameVersion"]["S"],
                            {m["projectId"]: m for m in mods})
    if not added:
        raise ApiError(409, "Ese mod ya está en el modpack.")
    _save_mods(user_id, modpack_id, pack, mods + added)
    return {"added": [m["title"] for m in added], "count": len(mods) + len(added)}


def remove_mod(user_id: str, modpack_id: str, project_id: str) -> dict:
    pack = _pack_or_404(user_id, modpack_id)
    _save_mods(user_id, modpack_id, pack, modding.without(modpack_mods(pack), project_id))
    return {"ok": True}


def download(user_id: str, modpack_id: str) -> dict:
    pack = _pack_or_404(user_id, modpack_id)
    mods = modpack_mods(pack)
    if not mods:
        raise ApiError(409, "El modpack no tiene mods todavía.")
    version = pack["gameVersion"]["S"]
    data = modding.mrpack(pack["name"]["S"], version, modding.forge_for(version), mods,
                          pack.get("updatedAt", {}).get("N", "1"))
    return {"_raw": modding.download_response(pack["name"]["S"], data)}


ROUTES = {
    "GET /modpacks": lambda u, e, p: list_all(u),
    "POST /modpacks": lambda u, e, p: create(u, _body(e)),
    "PATCH /modpacks/{modpackId}": lambda u, e, p: rename(u, p["modpackId"], _body(e)),
    "DELETE /modpacks/{modpackId}": lambda u, e, p: delete(u, p["modpackId"]),
    "POST /modpacks/{modpackId}/mods": lambda u, e, p: add_mod(u, p["modpackId"], _body(e)),
    "DELETE /modpacks/{modpackId}/mods/{projectId}": lambda u, e, p: remove_mod(u, p["modpackId"], p["projectId"]),
    "GET /modpacks/{modpackId}/descargar": lambda u, e, p: download(u, p["modpackId"]),
}


def main(event, context):
    user_id = get_user_id(event)
    handler = ROUTES.get(route_key(event))
    if not handler:
        return response(event, 404, {"error": "Ruta no encontrada"})
    try:
        status = 201 if route_key(event) == "POST /modpacks" else 200
        result = handler(user_id, event, event.get("pathParameters") or {})
        if "_raw" in result:  # descarga de archivo, no JSON
            return result["_raw"]
        return response(event, status, result)
    except (ApiError, modding.ModError) as err:
        return response(event, err.status, {"error": err.message})
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return response(event, 409, {"error": "El modpack cambió mientras guardabas. Intenta de nuevo."})
        raise
