"""Ejecuta los comandos del bot de Discord (lo invoca discord-interactions en segundo plano).

El bot no tiene lógica propia de servidores ni de cobros: llama a las mismas
Lambdas que usa la página (server-status, server-start, server-stop,
recharge-create) con la identidad del usuario vinculado. Así cada regla
(saldo mínimo, planes, Forge, Spot, montos de CoDi) vive en un solo lugar.

Al terminar edita el mensaje "pensando…" con el resultado, usando el token de
la interacción (dura 15 min y no necesita el token del bot).
"""

import base64
import json
import os
import urllib.error
import urllib.request
import uuid
from decimal import Decimal

import boto3

from common import get_balance_cents, logger, mxn, mxn_cents
from discord_common import LinkError, link, unlink, user_for_discord
from discord_interactions import discord_user

DISCORD_API = "https://discord.com/api/v10"
FUNCTIONS = {
    "status": os.environ.get("SERVER_STATUS_FN", ""),
    "start": os.environ.get("SERVER_START_FN", ""),
    "stop": os.environ.get("SERVER_STOP_FN", ""),
    "recharge": os.environ.get("RECHARGE_CREATE_FN", ""),
}
SITE_URL = os.environ.get("SITE_URL", "")

GREEN, BLUE, YELLOW, RED = 0x5BB346, 0x539FE5, 0xFFD23F, 0xE84A4A
STATUS_LABEL = {
    "STOPPED": "Apagado", "STARTING": "Encendiendo la máquina", "BOOTING": "Iniciando Minecraft",
    "RUNNING": "Encendido", "STOPPING": "Apagando",
}
NOT_LINKED = ("Primero vincula tu cuenta: en la página de Spawn Cloud, en la pestaña **Discord**, "
              "genera un código y escríbelo aquí con `/vincular`.")

lambda_client = boto3.client("lambda")


class Reply:
    """Lo que se le contesta al usuario: texto, un embed y quizá una imagen."""

    def __init__(self, title: str, text: str = "", color: int = BLUE, fields=None, image: bytes | None = None):
        self.title, self.text, self.color, self.fields, self.image = title, text, color, fields or [], image

    def payload(self) -> dict:
        embed = {"title": self.title, "description": self.text, "color": self.color,
                 "fields": [{"name": n, "value": v, "inline": True} for n, v in self.fields]}
        if self.image:
            embed["image"] = {"url": "attachment://codi.png"}
        data = {"content": "", "embeds": [embed]}
        if self.image:
            data["attachments"] = [{"id": 0, "filename": "codi.png"}]
        return data


def call_api(name: str, user_id: str, body: dict | None = None) -> tuple[int, dict]:
    """Invoca la Lambda de la API como si la petición viniera de la página."""
    event = {
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": user_id}}}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
    }
    res = lambda_client.invoke(FunctionName=FUNCTIONS[name], Payload=json.dumps(event).encode())
    out = json.loads(res["Payload"].read() or b"{}")
    if res.get("FunctionError") or "statusCode" not in out:
        logger.error("La Lambda %s falló: %s", name, out)
        return 500, {"error": "Algo salió mal. Intenta de nuevo en unos minutos."}
    return out["statusCode"], json.loads(out.get("body") or "{}")


def _option(data: dict, name: str, default=None):
    return next((o["value"] for o in data.get("options", []) if o["name"] == name), default)


def _money(pesos) -> str:
    return mxn(Decimal(str(pesos)))


# ------------------------------------------------------------------ comandos ---

def cmd_vincular(user, data):
    try:
        link(user["id"], user.get("global_name") or user.get("username", ""), _option(data, "codigo", ""))
    except LinkError as err:
        return Reply("No se pudo vincular", str(err), RED)
    return Reply("Cuenta vinculada", "Tu Discord ya controla tu Spawn Cloud. Prueba `/estado`.", GREEN)


def cmd_desvincular(user, data):
    user_id = user_for_discord(user["id"])
    if not user_id or not unlink(user_id):
        return Reply("Sin vincular", "Este Discord no está vinculado a ninguna cuenta.", YELLOW)
    return Reply("Cuenta desvinculada", "El bot ya no puede usar tu cuenta de Spawn Cloud.", GREEN)


def cmd_saldo(user_id, data):
    return Reply("Tu saldo", f"**{mxn_cents(get_balance_cents(user_id))}**\n"
                             "Recarga con `/recargar` o en la página.", BLUE)


def cmd_recargar(user_id, data):
    method = _option(data, "metodo", "qr")
    request = {"amount": _option(data, "monto"), "method": method}
    if method == "phone":
        phone = _option(data, "celular") or _saved_phone(user_id)
        if not phone:
            return Reply("Falta tu celular", "Escribe tu número en la opción `celular` (10 dígitos).", YELLOW)
        request["phoneNumber"] = phone
    status, body = call_api("recharge", user_id, request)
    if status != 201:
        return Reply("No se pudo crear la recarga", body.get("error", ""), RED)
    if body.get("method") == "phone":
        return Reply(
            f"Cobro de {_money(body['amount'])} enviado a tu celular",
            f"Abre la app de tu banco (CoDi) en el celular que termina en {body.get('phoneLast4')} y acepta el "
            f"cobro. Vence <t:{body['expiresAt']}:R>. El saldo se acredita solo; revísalo con `/saldo`.\n\n"
            "¿No te llegó? Algunas apps, como Spin by OXXO, no reciben cobros al celular. "
            "En ese caso usa `/recargar` con el método QR.",
            YELLOW,
        )
    image = None
    if body.get("qrImage"):
        image = base64.b64decode(body["qrImage"].split(",", 1)[-1])
    return Reply(
        f"Recarga de {_money(body['amount'])} con CoDi",
        "Escanea el QR desde la app de tu banco (CoDi). "
        f"Vence <t:{body['expiresAt']}:R>. El saldo se acredita solo; revísalo con `/saldo`.",
        YELLOW, image=image,
    )


def _saved_phone(user_id: str) -> str | None:
    from common import TABLE_NAME, dynamodb
    item = dynamodb.get_item(TableName=TABLE_NAME, Key={"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
                             ProjectionExpression="codiPhone").get("Item", {})
    return item.get("codiPhone", {}).get("S")


def cmd_estado(user_id, data):
    status, srv = call_api("status", user_id)
    if status != 200:
        return Reply("No se pudo leer tu servidor", srv.get("error", ""), RED)
    st = srv["status"]
    label = STATUS_LABEL.get(st, st)
    if st == "STOPPED":
        notes = []
        if srv.get("bootError"):
            notes.append(f"La última vez no arrancó: {srv['bootError']}")
        if srv.get("interrupted"):
            notes.append("La última sesión se apagó porque la capacidad ociosa dejó de estar disponible (modo económico). "
                         "Tu mundo se guardó.")
        notes.append("Enciéndelo con `/encender`.")
        return Reply(f"Servidor: {label}", "\n".join(notes), BLUE, [("Saldo", _money(srv["balance"]))])
    if st == "RUNNING":
        mode = " · económico" if srv.get("mode") == "economico" else ""
        hours = f"~{srv['minutesLeft'] / 60:.1f} h" if srv.get("minutesLeft") is not None else "—"
        return Reply(f"Servidor: {label}", f"Dirección: `{srv['address']}`", GREEN, [
            ("Mundo", srv.get("worldName") or "—"),
            ("Versión", (srv.get("version") or "—") + (f" · Forge {srv['forgeVersion']}" if srv.get("forgeVersion") else "")),
            ("Esta sesión", f"{_money(srv['sessionCost'])} ({_money(srv['pricePerHour'])}/h{mode})"),
            ("Saldo alcanza para", hours),
            ("Se apaga si nadie juega", f"{srv['idleMinutes']} min"),
        ])
    text = {"STARTING": "La máquina se está encendiendo.",
            "BOOTING": "Minecraft se está instalando e iniciando. Usa `/estado` en un rato para ver la dirección.",
            "STOPPING": "Guardando tu mundo y apagando."}.get(st, "")
    return Reply(f"Servidor: {label}", text, YELLOW)


def cmd_encender(user_id, data):
    body = {
        "plan": _option(data, "plan", "basico"),
        "mode": _option(data, "modo", "estable"),
        "idleMinutes": _option(data, "inactividad", 30),
        "version": _option(data, "version", "latest"),
        "worldId": _option(data, "mundo", ""),
        "templateId": _option(data, "plantilla", ""),
    }
    status, res = call_api("start", user_id, body)
    if status != 202:
        return Reply("No se pudo encender", res.get("error", ""), RED)
    mode = "económico" if res.get("mode") == "economico" else "estable"
    return Reply("Encendiendo tu servidor",
                 f"Plan {res['plan']} ({mode}), Minecraft {res['version']}. "
                 "Tarda unos minutos; usa `/estado` para ver la dirección cuando esté listo.", GREEN)


def cmd_apagar(user_id, data):
    status, res = call_api("stop", user_id)
    if status != 202:
        return Reply("No se pudo apagar", res.get("error", ""), YELLOW)
    return Reply("Apagando", res.get("message", ""), GREEN)


ACCOUNT_COMMANDS = {"vincular": cmd_vincular, "desvincular": cmd_desvincular}
USER_COMMANDS = {"saldo": cmd_saldo, "recargar": cmd_recargar, "estado": cmd_estado,
                 "encender": cmd_encender, "apagar": cmd_apagar}


def run(interaction: dict) -> Reply:
    data = interaction.get("data") or {}
    name = data.get("name", "")
    user = discord_user(interaction)
    if name in ACCOUNT_COMMANDS:
        return ACCOUNT_COMMANDS[name](user, data)
    if name not in USER_COMMANDS:
        return Reply("Comando desconocido", "", RED)
    user_id = user_for_discord(user.get("id", ""))
    if not user_id:
        return Reply("Cuenta sin vincular", NOT_LINKED, YELLOW)
    return USER_COMMANDS[name](user_id, data)


# ------------------------------------------------------------ editar mensaje ---

def edit_original(interaction: dict, reply: Reply) -> None:
    url = f"{DISCORD_API}/webhooks/{interaction['application_id']}/{interaction['token']}/messages/@original"
    payload = json.dumps(reply.payload()).encode()
    # Discord pide este formato de User-Agent a los bots
    headers = {"User-Agent": f"DiscordBot ({SITE_URL or 'https://discord.com'}, 1.0)"}
    if reply.image:
        # multipart: el JSON y la imagen del QR en la misma petición
        boundary = uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
            f"Content-Type: application/json\r\n\r\n".encode() + payload + b"\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"codi.png\"\r\n"
            f"Content-Type: image/png\r\n\r\n".encode() + reply.image + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    else:
        data = payload
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method="PATCH", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            res.read()
    except urllib.error.HTTPError as err:
        logger.error("Discord rechazó la respuesta: %s %s", err.code, err.read()[:500])
        raise


def main(event, context):
    try:
        reply = run(event)
    except Exception:  # noqa: BLE001 - el usuario siempre recibe respuesta
        logger.exception("Error en el comando de Discord")
        reply = Reply("Algo salió mal", "Intenta de nuevo en unos minutos.", RED)
    # Sin reintentos (CDK: retry_attempts=0): repetir /recargar crearía otro cobro
    try:
        edit_original(event, reply)
    except (urllib.error.URLError, OSError):
        return {"ok": False}
    return {"ok": True}
