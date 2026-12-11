"""Registra los comandos del bot en Discord y, si se da, la URL del endpoint.

Se corre una vez desde tu PC (y otra si cambian los comandos). Usa solo la
librería estándar.

    set DISCORD_BOT_TOKEN=...            (Developer Portal -> Bot -> Reset Token)
    py tools\\register_discord_commands.py <APPLICATION_ID> [URL_DE_INTERACCIONES]

La URL es la salida DiscordInteractionsUrl de cdk deploy. Discord la valida al
guardarla mandando un PING firmado, así que el stack ya debe estar desplegado
con discord_public_key en cdk.json.
"""

import json
import os
import sys
import urllib.error
import urllib.request

API = "https://discord.com/api/v10"
STRING, INTEGER, NUMBER = 3, 4, 10
# Comandos en servidores, en DM con el bot y en cualquier chat (instalado en la cuenta)
EVERYWHERE = {"contexts": [0, 1, 2], "integration_types": [0, 1]}

PLANS = [{"name": "Básico (4 GB)", "value": "basico"}, {"name": "Medio (8 GB)", "value": "medio"},
         {"name": "Alto (16 GB)", "value": "alto"}]
MODES = [{"name": "Estable", "value": "estable"}, {"name": "Económico (mitad de precio)", "value": "economico"}]
IDLE = [{"name": f"{m} minutos", "value": m} for m in range(5, 61, 5)]

COMMANDS = [
    {"name": "vincular", "description": "Vincula tu cuenta de Spawn Cloud con el código de la página",
     "options": [{"type": STRING, "name": "codigo", "description": "Código de 8 caracteres (p. ej: ABCD-EFGH)",
                  "required": True, "max_length": 12}]},
    {"name": "desvincular", "description": "Quita el vínculo entre este Discord y Spawn Cloud"},
    {"name": "estado", "description": "Estado de tu servidor de Minecraft"},
    {"name": "saldo", "description": "Tu saldo de Spawn Cloud"},
    {"name": "recargar", "description": "Recarga saldo con CoDi: QR o cobro a tu celular",
     "options": [{"type": NUMBER, "name": "monto", "description": "Monto en pesos, de 10 a 1000",
                  "required": True, "min_value": 10, "max_value": 1000},
                 {"type": STRING, "name": "metodo", "description": "QR (por defecto) o cobro a tu celular",
                  "choices": [{"name": "Código QR", "value": "qr"}, {"name": "Número de celular", "value": "phone"}]},
                 {"type": STRING, "name": "celular", "description": "10 dígitos; si no lo escribes, uso el que ya usaste",
                  "min_length": 10, "max_length": 14}]},
    {"name": "encender", "description": "Enciende tu servidor de Minecraft",
     "options": [
         {"type": STRING, "name": "mundo", "description": "Mundo a abrir", "required": True, "autocomplete": True},
         {"type": STRING, "name": "plantilla", "description": "Plantilla de configuración", "required": True,
          "autocomplete": True},
         {"type": STRING, "name": "plan", "description": "RAM del servidor (Básico si no eliges)", "choices": PLANS},
         {"type": STRING, "name": "modo", "description": "Estable si no eliges", "choices": MODES},
         {"type": INTEGER, "name": "inactividad", "description": "Apagar si nadie juega (30 min si no eliges)",
          "choices": IDLE},
         {"type": STRING, "name": "version", "description": "Versión de Minecraft (la más reciente si no eliges)",
          "max_length": 32, "autocomplete": True},
     ]},
    {"name": "apagar", "description": "Guarda tu mundo y apaga el servidor"},
]


def call(method: str, path: str, token: str, body) -> dict:
    req = urllib.request.Request(f"{API}{path}", data=json.dumps(body).encode(), method=method, headers={
        "Authorization": f"Bot {token}", "Content-Type": "application/json",
        "User-Agent": "DiscordBot (https://discord.com, 1.0)",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as err:
        sys.exit(f"Discord respondió {err.code}: {err.read().decode()[:800]}")


def main():
    token = os.environ.get("DISCORD_BOT_TOKEN")
    if not token or len(sys.argv) < 2:
        sys.exit("Uso: set DISCORD_BOT_TOKEN=...  y luego  py tools\\register_discord_commands.py <APPLICATION_ID> [URL]")
    app_id = sys.argv[1]
    done = call("PUT", f"/applications/{app_id}/commands", token, [{**c, **EVERYWHERE} for c in COMMANDS])
    print(f"Comandos registrados: {', '.join('/' + c['name'] for c in done)}")
    if len(sys.argv) > 2:
        call("PATCH", "/applications/@me", token, {"interactions_endpoint_url": sys.argv[2]})
        print(f"Endpoint de interacciones: {sys.argv[2]}")


if __name__ == "__main__":
    main()
