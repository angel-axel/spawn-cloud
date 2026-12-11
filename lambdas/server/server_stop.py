"""POST /servidor/apagar: el usuario apaga su servidor.

Si Minecraft ya arrancó, se guarda el mundo y se termina la EC2. Si todavía
estaba arrancando, se termina sin guardar (el mundo nunca se abrió). El cobro
final lo hace server_ec2_events cuando la instancia termina de verdad.
"""

import logging
import time

from common import get_user_id, response
from servers_common import boot_signals, cancel_boot, get_server, mark_ready, request_stop, s

logger = logging.getLogger()


def _confirm_ready(user_id: str) -> None:
    """Minecraft pudo quedar listo hace segundos sin que el taxímetro lo anotara aún
    (lo revisa cada minuto). Se consulta la señal ServerAlive al momento: si ya
    respondió, el apagado guarda el mundo en vez de cancelar el arranque sin guardar."""
    srv = get_server(user_id, consistent=True)
    if not srv or s(srv, "status") != "RUNNING" or "readyAt" in srv or not s(srv, "instanceId"):
        return
    iid = s(srv, "instanceId")
    now = int(time.time())
    since = int((srv.get("startedAt") or srv.get("launchedAt") or {"N": str(now - 3600)})["N"])
    try:
        alive = boot_signals([iid], since, now)[iid]["alive"]
    except Exception:  # sin la señal se sigue como antes: cancelar el arranque
        logger.exception("No se pudo leer ServerAlive de %s", iid)
        return
    if alive:
        mark_ready(user_id, iid, alive)


def main(event, context):
    user_id = get_user_id(event)
    _confirm_ready(user_id)
    if cancel_boot(user_id):
        return response(event, 202, {"status": "STOPPING", "message": "Cancelando el arranque…"})
    if not request_stop(user_id, "apagado por el usuario"):
        return response(event, 409, {"error": "Tu servidor no está encendido"})
    return response(event, 202, {
        "status": "STOPPING",
        "message": "Guardando tu mundo y apagando el servidor…",
    })
