"""POST /discord/interacciones: el endpoint que Discord llama con cada comando del bot.

Es la única ruta pública además del webhook de pey, así que lo primero es
verificar la firma Ed25519 de Discord (headers X-Signature-*): sin firma válida
responde 401 y no hace nada más.

Discord exige respuesta en 3 segundos, y encender un servidor o crear un cobro
CoDi puede tardar más. Por eso:
    PING            -> PONG (Discord lo usa para validar la URL)
    autocompletar   -> se responde aquí mismo (mundos y plantillas del usuario,
                       versiones de Minecraft)
    comando         -> "pensando…" (solo lo ve quien lo usó) y se pasa a
                       discord-worker en segundo plano, que edita ese mensaje
"""

import json
import os
import time

import boto3

from common import logger, raw_body, response
from discord_common import user_for_discord
from ed25519_verify import verify
from minecraft_versions import recent_releases
from templates_common import list_templates
from worlds_common import list_worlds, txt, world_loader

PUBLIC_KEY = os.environ.get("DISCORD_PUBLIC_KEY", "")
WORKER_FN = os.environ.get("DISCORD_WORKER_FN", "")
MAX_SKEW_SECONDS = 5 * 60  # una petición firmada vieja no se acepta (repetición)

PING, COMMAND, AUTOCOMPLETE = 1, 2, 4
PONG, DEFERRED, CHOICES = 1, 5, 8
EPHEMERAL = 64  # el mensaje solo lo ve quien escribió el comando

lambda_client = boto3.client("lambda")


def _header(event, name: str) -> str:
    # HTTP API entrega los headers en minúsculas
    return (event.get("headers") or {}).get(name.lower(), "")


def _signed(event, body: str) -> bool:
    if not PUBLIC_KEY:
        return False
    timestamp = _header(event, "X-Signature-Timestamp")
    try:
        sig = bytes.fromhex(_header(event, "X-Signature-Ed25519"))
        key = bytes.fromhex(PUBLIC_KEY)
        if abs(time.time() - int(timestamp)) > MAX_SKEW_SECONDS:
            return False
    except ValueError:
        return False
    return verify(key, timestamp.encode() + body.encode(), sig)


def discord_user(interaction: dict) -> dict:
    # En un servidor viene en member.user; en mensaje directo, en user
    return (interaction.get("member") or {}).get("user") or interaction.get("user") or {}


def _autocomplete(interaction: dict) -> list[dict]:
    user_id = user_for_discord(discord_user(interaction).get("id", ""))
    if not user_id:
        return []
    focused = next((o for o in interaction["data"].get("options", []) if o.get("focused")), None)
    if not focused:
        return []
    typed = str(focused.get("value", "")).lower()
    if focused["name"] == "version":
        # Las mismas versiones oficiales que lista la página; las más nuevas primero
        found = [v for v in recent_releases() if v.startswith(typed)]
        latest = [{"name": "Más reciente", "value": "latest"}] if not typed else []
        return (latest + [{"name": v, "value": v} for v in found])[:25]
    if focused["name"] == "mundo":
        items = [(txt(w, "name", "Mundo") + (" · Forge" if world_loader(w) == "forge" else ""),
                  w["sk"]["S"].removeprefix("WORLD#")) for w in list_worlds(user_id)]
    elif focused["name"] == "plantilla":
        items = [(txt(t, "name", "Plantilla"), t["sk"]["S"].removeprefix("TEMPLATE#"))
                 for t in list_templates(user_id)]
    else:
        return []
    # Discord acepta hasta 25 opciones y nombres de 100 caracteres
    return [{"name": name[:100], "value": value} for name, value in items if typed in name.lower()][:25]


def main(event, context):
    body = raw_body(event)
    if not _signed(event, body):
        return response(event, 401, {"error": "firma inválida"})
    interaction = json.loads(body)
    kind = interaction.get("type")

    if kind == PING:
        return response(event, 200, {"type": PONG})
    if kind == AUTOCOMPLETE:
        return response(event, 200, {"type": CHOICES, "data": {"choices": _autocomplete(interaction)}})
    if kind == COMMAND:
        # El token de la interacción dura 15 min: el worker lo usa para editar la respuesta
        lambda_client.invoke(FunctionName=WORKER_FN, InvocationType="Event",
                             Payload=json.dumps(interaction).encode())
        logger.info("Comando /%s de Discord %s", interaction.get("data", {}).get("name"),
                    discord_user(interaction).get("id"))
        return response(event, 200, {"type": DEFERRED, "data": {"flags": EPHEMERAL}})
    return response(event, 400, {"error": "tipo de interacción no soportado"})
