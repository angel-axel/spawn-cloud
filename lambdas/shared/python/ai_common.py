"""Modpacks con IA: precios, límites y registro de cada trabajo.

Registros bajo USER#<userId>:
  AIJOB#<jobId>   status (PENDING|RUNNING|DONE|FAILED), prompt, size, gameVersion,
                  step, message, modCount, modpackId, chargedCents, error, expiresAt (TTL)
  PROFILE         aiStrikeDay + aiStrikes (protección contra uso indebido),
                  aiActiveJob + aiActiveSince (un trabajo a la vez por usuario)

Flujo: la API valida, aparta el lugar del usuario y lanza el agente de forma
asíncrona. El agente arma la lista y, solo si sale bien, cobra y guarda el
modpack en una misma transacción. Si algo falla no se cobra nada.
"""

import time
from datetime import datetime, timedelta, timezone

from common import TABLE_NAME, dynamodb

# Tamaño del modpack (máximo de mods, contando dependencias) -> precio en centavos
PRICES_CENTS = {15: 250, 30: 500, 45: 750}
SIZES = sorted(PRICES_CENTS)
MIN_MODS = 5                       # con menos, el trabajo se da por fallido y no se cobra
MIN_DOWNLOADS = 100_000            # "popular": descargas mínimas en Modrinth del mod elegido
# Protección contra uso indebido: cada trabajo que termina sin suficientes mods (y por
# lo tanto sin cobro) suma un punto. Con MAX_STRIKES puntos en el día ya no se aceptan
# más hasta mañana (hora del centro). Los que salen bien y se cobran no suman.
MAX_STRIKES = 5
STALE_JOB_SECONDS = 15 * 60        # un trabajo que lleva más que esto ya no bloquea uno nuevo
JOB_TTL_SECONDS = 7 * 24 * 3600
PROMPT_MIN, PROMPT_MAX = 10, 300
# Vueltas máximas del agente por tamaño: acota el costo aunque el modelo se alargue
MAX_TURNS = {15: 25, 30: 40, 45: 55}

MX = timezone(timedelta(hours=-6))  # México no tiene horario de verano desde 2022


def job_key(user_id: str, job_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"AIJOB#{job_id}"}}


def profile_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}}


def today() -> str:
    return datetime.now(MX).strftime("%Y-%m-%d")


def price_for(mod_count: int) -> int:
    """Se cobra el paquete más chico que alcanza para los mods entregados.

    Si pidió 45 y el agente solo encontró 22 que cumplen las reglas, paga el de 30.
    """
    for size in SIZES:
        if mod_count <= size:
            return PRICES_CENTS[size]
    return PRICES_CENTS[SIZES[-1]]


def get_job(user_id: str, job_id: str) -> dict | None:
    return dynamodb.get_item(TableName=TABLE_NAME, Key=job_key(user_id, job_id),
                             ConsistentRead=True).get("Item")


def update_job(user_id: str, job_id: str, **fields) -> None:
    """SET de los campos dados (str o int). None borra el campo."""
    sets, removes, values, names = [], [], {}, {}
    for i, (k, v) in enumerate(fields.items()):
        names[f"#f{i}"] = k
        if v is None:
            removes.append(f"#f{i}")
        else:
            sets.append(f"#f{i} = :v{i}")
            values[f":v{i}"] = {"N": str(v)} if isinstance(v, int) else {"S": str(v)}
    expr = ("SET " + ", ".join(sets) if sets else "") + (" REMOVE " + ", ".join(removes) if removes else "")
    kw = {"TableName": TABLE_NAME, "Key": job_key(user_id, job_id), "UpdateExpression": expr.strip(),
          "ExpressionAttributeNames": names, "ConditionExpression": "attribute_exists(pk)"}
    if values:
        kw["ExpressionAttributeValues"] = values
    dynamodb.update_item(**kw)


def strikes_today(profile: dict) -> int:
    if profile.get("aiStrikeDay", {}).get("S") != today():
        return 0
    return int(profile.get("aiStrikes", {}).get("N", 0))


def add_strike(user_id: str) -> None:
    """Suma un punto de protección. Dos intentos: mismo día (suma) o día nuevo (empieza en 1)."""
    day = today()
    attempts = [
        ("ADD aiStrikes :one", "aiStrikeDay = :day"),
        ("SET aiStrikeDay = :day, aiStrikes = :one", "attribute_not_exists(aiStrikeDay) OR aiStrikeDay <> :day"),
    ]
    for update, cond in attempts:
        try:
            dynamodb.update_item(TableName=TABLE_NAME, Key=profile_key(user_id), UpdateExpression=update,
                                 ConditionExpression=cond,
                                 ExpressionAttributeValues={":day": {"S": day}, ":one": {"N": "1"}})
            return
        except dynamodb.exceptions.ConditionalCheckFailedException:
            continue


def release_slot(user_id: str, job_id: str) -> None:
    """Libera el lugar del usuario, solo si sigue siendo de este trabajo."""
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=profile_key(user_id),
            UpdateExpression="REMOVE aiActiveJob, aiActiveSince",
            ConditionExpression="aiActiveJob = :job",
            ExpressionAttributeValues={":job": {"S": job_id}},
        )
    except dynamodb.exceptions.ConditionalCheckFailedException:
        pass


def now() -> int:
    return int(time.time())
