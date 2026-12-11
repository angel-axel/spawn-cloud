"""/modpacks/ia: el usuario describe un modpack y un agente IA lo arma.

    GET  /modpacks/ia             precios, tamaños, cuántos le quedan hoy y si hay uno en curso
    POST /modpacks/ia             {"prompt", "size": 15|30|45, "version"} -> 202 {"jobId"}
    GET  /modpacks/ia/{jobId}     estado del trabajo (la página hace polling)

Aquí solo se valida y se aparta el lugar; el trabajo lo hace modpack_agent
(invocación asíncrona). El cobro ocurre al final y solo si sale bien.
"""

import json
import os

import boto3
from botocore.exceptions import ClientError

import modding
from ai_common import (JOB_TTL_SECONDS, MAX_STRIKES, MIN_MODS, PRICES_CENTS, PROMPT_MAX, PROMPT_MIN,
                       SIZES, STALE_JOB_SECONDS, add_strike, get_job, job_key, now, profile_key, release_slot,
                       strikes_today, today)
from ai_safety import MESSAGES, GuardrailUnavailable, check as safety_check
from common import (TABLE_NAME, cents_to_pesos, dynamodb, get_user_id, is_ulid, logger, mxn_cents,
                    new_ulid, response, route_key)
from modpacks_common import MAX_MODPACKS

AGENT_FUNCTION = os.environ.get("AI_AGENT_FUNCTION", "")
lambda_client = boto3.client("lambda")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _num(item: dict, key: str, default: int = 0) -> int:
    return int(item.get(key, {}).get("N", default))


def _profile(user_id: str) -> dict:
    return dynamodb.get_item(TableName=TABLE_NAME, Key=profile_key(user_id),
                             ConsistentRead=True).get("Item") or {}


def _public_job(job: dict) -> dict:
    status = job["status"]["S"]
    error = job.get("error", {}).get("S")
    # Si la Lambda del agente murió (tiempo agotado), el trabajo se queda en RUNNING:
    # pasado el tiempo máximo se muestra como fallido. El cobro nunca ocurrió.
    if status in ("PENDING", "RUNNING") and _num(job, "createdAt") < now() - STALE_JOB_SECONDS:
        status, error = "FAILED", "Tardó demasiado y se canceló. No se te cobró nada."
    return {
        "jobId": job["sk"]["S"].removeprefix("AIJOB#"),
        "status": status,
        "prompt": job["prompt"]["S"],
        "size": _num(job, "size"),
        "version": job["gameVersion"]["S"],
        "step": _num(job, "step"),
        "modCount": _num(job, "modCount"),
        "message": job.get("message", {}).get("S"),
        "modpackId": job.get("modpackId", {}).get("S"),
        "charged": cents_to_pesos(_num(job, "chargedCents")),
        "error": error,
    }


def options(user_id: str, event, path) -> dict:
    profile = _profile(user_id)
    active = profile.get("aiActiveJob", {}).get("S")
    if active and _num(profile, "aiActiveSince") < now() - STALE_JOB_SECONDS:
        active = None
    return {
        "sizes": [{"size": s, "price": cents_to_pesos(PRICES_CENTS[s])} for s in SIZES],
        "versions": modding.forge_versions(),
        "strikes": strikes_today(profile),
        "maxStrikes": MAX_STRIKES,
        "activeJobId": active,
        "minMods": MIN_MODS,
    }


def _take_slot(user_id: str, job_id: str) -> None:
    """Aparta el trabajo: uno a la vez y menos de MAX_STRIKES puntos de protección hoy.

    Una escritura condicional: ni con peticiones simultáneas entran dos.
    """
    t = now()
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=profile_key(user_id),
            UpdateExpression="SET aiActiveJob = :job, aiActiveSince = :t",
            ConditionExpression=("(attribute_not_exists(aiActiveJob) OR aiActiveSince < :stale) AND "
                                 "(attribute_not_exists(aiStrikeDay) OR aiStrikeDay <> :day OR aiStrikes < :max)"),
            ExpressionAttributeValues={":job": {"S": job_id}, ":t": {"N": str(t)},
                                       ":stale": {"N": str(t - STALE_JOB_SECONDS)}, ":day": {"S": today()},
                                       ":max": {"N": str(MAX_STRIKES)}},
        )
        return
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    profile = _profile(user_id)
    if profile.get("aiActiveJob") and _num(profile, "aiActiveSince") >= t - STALE_JOB_SECONDS:
        raise ApiError(409, "Ya tienes un modpack en preparación. Espera a que termine.")
    raise ApiError(429, f"Protección contra uso indebido: llegaste a {MAX_STRIKES} intentos fallidos "
                        "hoy. Vuelve a intentarlo mañana.")


def create_job(user_id: str, event, path) -> dict:
    try:
        body = json.loads(event.get("body") or "")
    except (json.JSONDecodeError, TypeError) as err:
        raise ApiError(400, "El body debe ser JSON válido") from err
    if not isinstance(body, dict):
        raise ApiError(400, "El body debe ser un objeto JSON")

    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not PROMPT_MIN <= len(prompt.strip()) <= PROMPT_MAX:
        raise ApiError(400, f"Describe tu modpack en {PROMPT_MIN} a {PROMPT_MAX} caracteres")
    prompt = " ".join(prompt.split())  # sin saltos de línea ni espacios de más
    # Las etiquetas que delimitan el pedido dentro del prompt del agente no se pueden imitar
    prompt = prompt.replace("<", "‹").replace(">", "›")
    size = body.get("size")
    if isinstance(size, bool) or size not in PRICES_CENTS:
        raise ApiError(400, "El tamaño debe ser 15, 30 o 45 mods")
    version = body.get("version")
    if not isinstance(version, str) or version not in modding.forge_versions():
        raise ApiError(400, "Elige una versión de Minecraft con Forge (1.17 o más nueva)")

    # Revisiones previas para avisar antes de gastar; la transacción final las vuelve a validar
    profile = _profile(user_id)
    strikes = strikes_today(profile)
    if strikes >= MAX_STRIKES:
        raise ApiError(429, f"Protección contra uso indebido: llegaste a {MAX_STRIKES} intentos fallidos "
                            "hoy. Vuelve a intentarlo mañana.")
    # Guardrail: inyección de instrucciones, groserías y contenido sexual. No se cobra, pero
    # suma un punto de protección (como un intento sin suficientes mods).
    try:
        verdict = safety_check(prompt)
    except GuardrailUnavailable as err:
        raise ApiError(503, "No se pudo revisar tu pedido. Intenta en un momento.") from err
    if verdict:
        add_strike(user_id)
        logger.warning("Pedido de IA bloqueado (%s) para %s", verdict, user_id)
        raise ApiError(400, f"{MESSAGES[verdict]} Protección contra uso indebido: "
                            f"{strikes + 1}/{MAX_STRIKES} hoy.")
    if _num(profile, "modpackCount") >= MAX_MODPACKS:
        raise ApiError(409, f"Máximo {MAX_MODPACKS} modpacks. Borra uno para crear otro.")
    price = PRICES_CENTS[size]
    if _num(profile, "balanceCents") < price:
        raise ApiError(402, f"Saldo insuficiente: este modpack cuesta hasta {mxn_cents(price)}.")

    job_id = new_ulid()
    _take_slot(user_id, job_id)
    t = now()
    dynamodb.put_item(TableName=TABLE_NAME, Item={
        **job_key(user_id, job_id), "status": {"S": "PENDING"}, "prompt": {"S": prompt},
        "size": {"N": str(size)}, "gameVersion": {"S": version}, "step": {"N": "0"},
        "modCount": {"N": "0"}, "message": {"S": "En espera…"}, "createdAt": {"N": str(t)},
        "expiresAt": {"N": str(t + JOB_TTL_SECONDS)},
    })
    try:
        lambda_client.invoke(FunctionName=AGENT_FUNCTION, InvocationType="Event",
                             Payload=json.dumps({"userId": user_id, "jobId": job_id}).encode())
    except ClientError:
        logger.exception("No se pudo lanzar el agente para %s", job_id)
        release_slot(user_id, job_id)
        dynamodb.update_item(TableName=TABLE_NAME, Key=job_key(user_id, job_id),
                             UpdateExpression="SET #s = :f, #e = :e",
                             ExpressionAttributeNames={"#s": "status", "#e": "error"},
                             ExpressionAttributeValues={":f": {"S": "FAILED"},
                                                        ":e": {"S": "No se pudo iniciar. No se te cobró nada."}})
        raise ApiError(503, "No se pudo iniciar el modpack con IA. Intenta en un momento.")
    return {"jobId": job_id, "status": "PENDING"}


def get_status(user_id: str, event, path) -> dict:
    job_id = path.get("jobId", "")
    job = get_job(user_id, job_id) if is_ulid(job_id) else None
    if not job:
        raise ApiError(404, "No se encontró ese modpack con IA")
    return _public_job(job)


ROUTES = {
    "GET /modpacks/ia": options,
    "POST /modpacks/ia": create_job,
    "GET /modpacks/ia/{jobId}": get_status,
}


def main(event, context):
    user_id = get_user_id(event)
    handler = ROUTES.get(route_key(event))
    if not handler:
        return response(event, 404, {"error": "Ruta no encontrada"})
    try:
        result = handler(user_id, event, event.get("pathParameters") or {})
        return response(event, 202 if route_key(event) == "POST /modpacks/ia" else 200, result)
    except (ApiError, modding.ModError) as err:
        return response(event, err.status, {"error": err.message})
