"""GET /servidor: estado del servidor para la página (se consulta con polling).

Estados para la página: STOPPED, STARTING (la EC2 arranca), BOOTING (la EC2 ya
corre pero Minecraft/Forge todavía se descarga o inicia), RUNNING (Minecraft
responde: ya se puede entrar) y STOPPING. Mientras está en BOOTING se revisa
aquí mismo la métrica ServerAlive, para no esperar al taxímetro.

Lee DynamoDB (y CloudWatch solo durante el arranque). Apagado: saldo, planes y versiones para el formulario.
Encendido: dirección, costo de la sesión, saldo estimado, minutos restantes y si
el mundo está cerca de su máximo (o si un guardado ya se rechazó).
"""

import time

from botocore.exceptions import ClientError

from common import cents_to_pesos, get_user_id, logger, response
from minecraft_versions import recent_releases
from worlds_common import (bytes_to_gb, get_profile, get_world, num as wnum, storage_limit, storage_used,
                           txt, world_quota)
from servers_common import PLANS, MIN_HOURS_TO_START, boot_signals, get_balance, get_server, mark_ready, n, s

PLANS_PUBLIC = {
    pid: {"name": p["name"], "pricePerHour": cents_to_pesos(p["rateCentsPerHour"]),
          "minBalance": cents_to_pesos(p["rateCentsPerHour"] * MIN_HOURS_TO_START),
          # Modo económico (Spot): mitad de precio, AWS puede reclamar la máquina
          "economyPricePerHour": cents_to_pesos(p["spotRateCentsPerHour"]),
          "economyMinBalance": cents_to_pesos(p["spotRateCentsPerHour"] * MIN_HOURS_TO_START),
          "ramGb": p["ramGb"]}  # RAM de la máquina (Java usa una parte; el resto, el sistema)
    for pid, p in PLANS.items()
}


def _ready_now(user_id: str, server: dict) -> bool:
    """¿Minecraft ya publicó ServerAlive? Si sí, lo deja marcado (readyAt)."""
    iid, started = s(server, "instanceId"), n(server, "startedAt")
    if not iid or not started:
        return False
    now = int(time.time())
    try:
        alive = boot_signals([iid], started - 60, now)[iid]["alive"]
    except ClientError:
        logger.exception("No se pudo leer ServerAlive de %s", iid)
        return False  # el taxímetro lo revisa cada minuto de todos modos
    if alive:
        mark_ready(user_id, iid, alive)
        return True
    return False


def main(event, context):
    user_id = get_user_id(event)
    server = get_server(user_id)
    balance = get_balance(user_id)

    if not server or s(server, "status") == "STOPPED":
        return response(event, 200, {
            "status": "STOPPED",
            "balance": cents_to_pesos(balance),
            "lastSessionCost": cents_to_pesos(n(server, "lastSessionCents")) if server else 0,
            # Si la última sesión no arrancó (mods con dependencias faltantes, etc.), por qué
            "bootError": s(server, "bootError") if server else None,
            # La última sesión (modo económico) terminó porque AWS reclamó la máquina
            "interrupted": bool(server and n(server, "interruptedAt")),
            "versions": recent_releases(),
            "plans": PLANS_PUBLIC,
        })

    status = s(server, "status")
    if status == "RUNNING" and not n(server, "readyAt"):
        status = "RUNNING" if _ready_now(user_id, server) else "BOOTING"

    world = get_world(user_id, s(server, "worldId")) if s(server, "worldId") else None
    rate = n(server, "rateCentsPerHour")
    started = n(server, "startedAt") or None
    ip = s(server, "publicIp")
    # El taxímetro cobra por minuto (desde que la EC2 corre, arranque incluido); aquí
    # se estima al segundo para que el contador de la página no avance a saltos
    elapsed = int(time.time()) - started if started else 0
    session_cents = max(n(server, "chargedCents"), rate * elapsed // 3600) if started else 0
    pending = session_cents - n(server, "chargedCents")

    # Avisos de tamaño del mundo en juego: si el próximo guardado no cabe, se pierde
    quota, rejected = None, False
    if world:
        quota = world_quota(world, storage_used(user_id), storage_limit(get_profile(user_id)))
        rejected = bool(started and wnum(world, "lastSaveRejectedAt") >= started)

    return response(event, 200, {
        "status": status,
        "plan": s(server, "plan"),
        "mode": s(server, "mode", "estable"),
        "interrupted": bool(n(server, "interruptedAt")),
        "worldId": s(server, "worldId"),
        "worldName": txt(world, "name") if world else None,
        "version": txt(world, "worldVersion") if world else None,
        "forgeVersion": txt(world, "forgeVersion") if world else None,  # None en Vanilla
        "templateId": s(server, "templateId"),
        "templateName": s(server, "templateName"),
        "pricePerHour": cents_to_pesos(rate),
        # La dirección solo cuando ya se puede entrar
        "address": f"{ip}:25565" if ip and status == "RUNNING" else None,
        "startedAt": started,
        "sessionCost": cents_to_pesos(session_cents),
        "balance": cents_to_pesos(max(0, balance - pending)),
        "minutesLeft": max(0, (balance - pending) * 60 // rate) if rate else None,
        "idleMinutes": n(server, "idleMinutes"),
        "stopReason": s(server, "stopReason"),
        "worldSizeWarning": bool(quota and quota["warning"]),
        "worldMaxGb": bytes_to_gb(quota["maxBytes"]) if quota else None,
        "saveRejected": rejected,
        "plans": PLANS_PUBLIC,
    })
