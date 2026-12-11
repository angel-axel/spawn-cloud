"""Lógica compartida de servidores: planes, cobro por tiempo y apagado.

Registros en la tabla:

    USER#<userId>         SERVER   el servidor del usuario (uno por usuario)
    INSTANCE#<instanceId> SERVER   instancia -> userId, para eventos de EC2 y alarmas

Campos principales del servidor:
    status          STOPPED | STARTING | RUNNING | STOPPING
    mode            estable (bajo demanda) | economico (Spot)
    interruptedAt   AWS reclamó la instancia Spot (aviso de 2 minutos); se muestra al apagar
    readyAt         cuándo Minecraft (Vanilla o Forge) terminó de arrancar: RUNNING sin
                    readyAt = la EC2 ya corre pero el juego todavía se instala o inicia
    bootError       por qué no arrancó (mods con dependencias faltantes, incompatibles…)
    startedAt       cuando EC2 reportó running; desde ahí se cobra
    chargedCents    lo cobrado en la sesión (sirve de versión para el bloqueo optimista)
    runningShard    existe mientras haya EC2 viva -> RunningIndex (GSI disperso)
    worldId, templateId, instanceId, publicIp, stopReason, ...
"""

import time

import boto3
from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger

RUNNING_INDEX = "RunningIndex"
RUNNING_SHARD = "RUNNING"

# Tarifas en centavos por hora.
# heapMb deja ~1.5 GB + 10% de la RAM libre: Java usa memoria fuera del heap
# y el autosave comprime el mundo. AL2023 no trae swap, así que si la RAM se
# acaba el OOM killer tumba a Java sin guardar.
#
# Dos modos por plan:
#   estable    instancia bajo demanda (instanceType), rateCentsPerHour
#   economico  instancia Spot a mitad de precio (spotRateCentsPerHour). Se pide con
#              EC2 Fleet entre spotTypes (mismos vCPU y RAM, todos Graviton) y AWS
#              puede reclamarla con 2 minutos de aviso; si no hay capacidad no enciende.
PLANS = {
    "basico": {"name": "Básico", "instanceType": "m7g.medium", "rateCentsPerHour": 250,
               "spotTypes": ["m7g.medium", "m6g.medium", "m8g.medium"], "spotRateCentsPerHour": 125,
               "heapMb": 2304, "ramGb": 4},
    "medio":  {"name": "Medio",  "instanceType": "m7g.large",  "rateCentsPerHour": 500,
               "spotTypes": ["m7g.large", "m6g.large", "m8g.large"], "spotRateCentsPerHour": 250,
               "heapMb": 5632, "ramGb": 8},
    "alto":   {"name": "Alto",   "instanceType": "m7g.xlarge", "rateCentsPerHour": 750,
               "spotTypes": ["m7g.xlarge", "m6g.xlarge", "m8g.xlarge"], "spotRateCentsPerHour": 375,
               "heapMb": 12288, "ramGb": 16},
}
MODES = ("estable", "economico")


def plan_rate(plan: dict, mode: str) -> int:
    return plan["spotRateCentsPerHour"] if mode == "economico" else plan["rateCentsPerHour"]


MIN_HOURS_TO_START = 1
BRIDGE_TTL_SECONDS = 24 * 3600   # el puente vive un día después de terminar
STOP_GRACE_SECONDS = 10 * 60         # tiempo para guardar y apagar antes de forzar
CANCEL_GRACE_SECONDS = 90            # arranque cancelado: no hay nada que guardar
START_TIMEOUT_SECONDS = 15 * 60      # si no llega a running en este tiempo, se cancela
HEARTBEAT_TIMEOUT_SECONDS = 12 * 60  # sin ServerAlive (cada 5 min) por este tiempo = colgado
BOOT_TIMEOUT_SECONDS = 25 * 60       # si Minecraft no arranca en este tiempo, se cancela

# Métricas que publica la instancia (namespace SpawnCloud, dimensión InstanceId):
#   ServerAlive = 1   cada 5 min, y en cuanto termina de arrancar, SOLO si Minecraft
#                     responde por RCON (el proceso Java vivo no basta)
#   BootFailed = n    el arranque falló; n dice por qué (lo decide bootstrap.sh leyendo
#                     el log de Minecraft/Forge)
BOOT_FAIL_REASONS = {
    1: "Faltan dependencias de algún mod. Revisa los mods del mundo.",
    2: "Hay mods incompatibles entre sí o repetidos. Revisa los mods del mundo.",
    3: "Minecraft se quedó sin memoria. Prueba un plan con más RAM o menos mods.",
    4: "Minecraft se cerró al arrancar. Revisa los mods del mundo.",
    5: "Minecraft no terminó de arrancar a tiempo.",
    6: "Tardó en arrancar más que el tiempo de inactividad que elegiste. Prueba con un tiempo mayor.",
}

ec2 = boto3.client("ec2")
ssm = boto3.client("ssm")
cloudwatch = boto3.client("cloudwatch")


def server_key(user_id: str) -> dict:
    return {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "SERVER"}}


def instance_key(instance_id: str) -> dict:
    return {"pk": {"S": f"INSTANCE#{instance_id}"}, "sk": {"S": "SERVER"}}


def alarm_name(instance_id: str) -> str:
    # Alarmas de inactividad de versiones anteriores; server_ec2_events las borra al terminar
    return f"spawncloud-idle-{instance_id}"


def get_server(user_id: str, consistent: bool = False) -> dict | None:
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=server_key(user_id),
                            ConsistentRead=consistent)
    return res.get("Item")


def bridge_for_instance(instance_id: str) -> dict | None:
    """El puente INSTANCE#, aunque la sesión ya haya terminado (lo usa world_saved)."""
    # Lectura fuerte: el puente se pudo haber escrito hace milisegundos
    res = dynamodb.get_item(TableName=TABLE_NAME, Key=instance_key(instance_id),
                            ConsistentRead=True)
    return res.get("Item")


def user_for_instance(instance_id: str) -> str | None:
    """Dueño de una instancia con sesión abierta (None si no existe o ya terminó)."""
    item = bridge_for_instance(instance_id)
    return item["userId"]["S"] if item and "endedAt" not in item else None


# Atajos para leer items del cliente de bajo nivel ({"N": "250"}, {"S": "x"})
def n(item: dict, field: str, default: int = 0) -> int:
    return int(item[field]["N"]) if field in item else default


def s(item: dict, field: str, default: str | None = None) -> str | None:
    return item[field]["S"] if field in item else default


def get_balance(user_id: str) -> int:
    res = dynamodb.get_item(
        TableName=TABLE_NAME,
        Key={"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
        ProjectionExpression="balanceCents",
        ConsistentRead=True,
    )
    return int(res.get("Item", {}).get("balanceCents", {}).get("N", "0"))


# --- Cobro ------------------------------------------------------------------

def bill_server(user_id: str, until_ts: int) -> dict:
    """Cobra el tiempo jugado hasta until_ts.

    Se cobra desde startedAt (la EC2 ya corre), aunque Minecraft todavía se esté
    instalando o arrancando: si el arranque fuera gratis, encender y cancelar en bucle
    daría tiempo de máquina sin pagar. Se calcula lo que se debe y se cobra solo la diferencia
    con chargedCents. Así un minuto saltado se recupera en el siguiente cobro
    y dos ejecuciones simultáneas no cobran doble (la segunda falla el
    candado, relee y ve diferencia 0). Nunca deja el saldo en negativo.

    Devuelve {"charged", "balance", "exhausted"}.
    """
    for _ in range(5):
        srv = get_server(user_id, consistent=True)
        if not srv or "startedAt" not in srv:
            return {"charged": 0, "balance": get_balance(user_id), "exhausted": False}

        rate = n(srv, "rateCentsPerHour")
        elapsed = max(0, until_ts - n(srv, "startedAt"))
        # Siempre desde el inicio: el redondeo hacia abajo no acumula error
        due = rate * elapsed // 3600
        prev = n(srv, "chargedCents")
        diff = due - prev
        balance = get_balance(user_id)

        if diff <= 0:
            return {"charged": 0, "balance": balance, "exhausted": balance <= 0}

        take = min(diff, balance)
        if take <= 0:
            return {"charged": 0, "balance": balance, "exhausted": True}

        try:
            dynamodb.transact_write_items(TransactItems=[
                {"Update": {
                    "TableName": TABLE_NAME,
                    "Key": server_key(user_id),
                    "UpdateExpression": "SET chargedCents = :new, lastBilledAt = :until",
                    "ConditionExpression": "chargedCents = :prev",  # bloqueo optimista
                    "ExpressionAttributeValues": {
                        ":new": {"N": str(prev + take)},
                        ":prev": {"N": str(prev)},
                        ":until": {"N": str(until_ts)},
                    },
                }},
                {"Update": {
                    "TableName": TABLE_NAME,
                    "Key": {"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
                    # ADD y no SET para no pisar una recarga que entre en paralelo
                    "UpdateExpression": "ADD balanceCents :neg",
                    "ConditionExpression": "balanceCents >= :take",
                    "ExpressionAttributeValues": {
                        ":neg": {"N": str(-take)},
                        ":take": {"N": str(take)},
                    },
                }},
            ])
        except ClientError as err:
            if err.response["Error"]["Code"] == "TransactionCanceledException":
                continue  # otro cobro o una recarga se metió en medio: releer
            raise

        new_balance = balance - take
        return {"charged": take, "balance": new_balance,
                "exhausted": take < diff or new_balance <= 0}

    # No se pierde nada: el siguiente cobro calcula desde startedAt
    logger.warning("No se pudo cobrar a %s tras varios intentos (mucha concurrencia)", user_id)
    return {"charged": 0, "balance": get_balance(user_id), "exhausted": False}


# --- Apagado ----------------------------------------------------------------

# Lo ve el usuario: sin nombrar al proveedor
INTERRUPTED_REASON = "La capacidad ociosa dejó de estar disponible (modo económico)"


def mark_interrupted(user_id: str, instance_id: str, ts: int) -> bool:
    """Aviso de interrupción Spot: pasa a STOPPING y lo deja anotado para la página.

    No manda SSM: la instancia ve el mismo aviso en su metadata y guarda el mundo
    sola (spot-watch en bootstrap.sh). AWS la termina a los 2 minutos y el evento
    de EC2 cierra la sesión y cobra como siempre. False si ya se estaba apagando.
    """
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET #st = :stopping, stopRequestedAt = :ts, stopReason = :r, interruptedAt = :ts",
            ConditionExpression="instanceId = :iid AND #st IN (:starting, :running)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":stopping": {"S": "STOPPING"}, ":starting": {"S": "STARTING"}, ":running": {"S": "RUNNING"},
                ":ts": {"N": str(ts)}, ":r": {"S": INTERRUPTED_REASON}, ":iid": {"S": instance_id},
            },
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    logger.warning("Spot %s de %s interrumpida por AWS", instance_id, user_id)
    return True


def request_stop(user_id: str, reason: str) -> bool:
    """Guarda el mundo y apaga. False si ya se estaba apagando.

    El paso a STOPPING es condicional para que la alarma, el taxímetro y el
    usuario no manden la orden varias veces. Si SSM no puede entregar el
    comando (agente aún no registrado o instancia colgada) se termina directo:
    se pierde lo jugado desde el último autosave, pero se deja de cobrar.
    """
    now = int(time.time())
    try:
        res = dynamodb.update_item(
            TableName=TABLE_NAME,
            Key=server_key(user_id),
            UpdateExpression="SET #st = :stopping, stopRequestedAt = :now, stopReason = :r",
            ConditionExpression="#st IN (:starting, :running)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":stopping": {"S": "STOPPING"}, ":starting": {"S": "STARTING"},
                ":running": {"S": "RUNNING"}, ":now": {"N": str(now)}, ":r": {"S": reason},
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise

    instance_id = s(res["Attributes"], "instanceId")
    if not instance_id:
        # Se pidió apagar antes de que server_start guardara la instancia;
        # el taxímetro lo limpia
        return True

    logger.info("Apagando %s (%s): %s", instance_id, user_id, reason)
    try:
        ssm.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Comment=f"Spawn Cloud: guardar y apagar ({reason})"[:100],
            Parameters={"commands": ["/opt/spawncloud/save-and-terminate.sh"],
                        "executionTimeout": ["900"]},
        )
    except ClientError as err:
        logger.warning("SSM no pudo con %s (%s): se termina directo", instance_id, err)
        try:
            force_terminate(instance_id)
        except ClientError:
            # El estado ya es STOPPING: el taxímetro la termina cuando venza el plazo
            logger.exception("Tampoco se pudo terminar %s", instance_id)
    return True


def boot_signals(instance_ids: list[str], since: int, now: int) -> dict:
    """{instanceId: {"alive": ts | None, "failed": código | None}} desde `since`.

    Una sola llamada a GetMetricData por cada 250 instancias (dos métricas cada una).
    """
    out = {iid: {"alive": None, "failed": None} for iid in instance_ids}
    for i in range(0, len(instance_ids), 250):
        chunk = instance_ids[i:i + 250]
        queries = []
        for n_, iid in enumerate(chunk):
            for kind, metric in (("a", "ServerAlive"), ("f", "BootFailed")):
                queries.append({
                    # El Id no admite guiones (i-0abc...): tipo + posición
                    "Id": f"{kind}{n_}", "ReturnData": True,
                    "MetricStat": {"Metric": {"Namespace": "SpawnCloud", "MetricName": metric,
                                              "Dimensions": [{"Name": "InstanceId", "Value": iid}]},
                                   "Period": 60, "Stat": "Maximum"},
                })
        res = cloudwatch.get_metric_data(StartTime=since, EndTime=now + 60, MetricDataQueries=queries)
        for r in res["MetricDataResults"]:
            if not r["Timestamps"]:
                continue
            iid = chunk[int(r["Id"][1:])]
            if r["Id"][0] == "a":
                out[iid]["alive"] = int(max(r["Timestamps"]).timestamp())
            else:
                out[iid]["failed"] = int(max(r["Values"]))
    return out


def mark_ready(user_id: str, instance_id: str, ts: int) -> bool:
    """Marca que Minecraft ya responde (una sola vez por sesión)."""
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET readyAt = :ts",
            ConditionExpression="instanceId = :iid AND #st = :running AND attribute_not_exists(readyAt)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":ts": {"N": str(ts)}, ":iid": {"S": instance_id},
                                       ":running": {"S": "RUNNING"}},
        )
        return True
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def fail_boot(user_id: str, instance_id: str, code: int) -> bool:
    """El juego no arrancó: se guarda el motivo y se termina la instancia sin guardar.

    No se guarda el mundo porque Minecraft nunca lo abrió: el de S3 sigue intacto,
    y subir lo que haya en disco solo arriesgaría guardar un mundo a medio convertir.
    """
    reason = BOOT_FAIL_REASONS.get(code, BOOT_FAIL_REASONS[4])
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET #st = :stopping, stopRequestedAt = :now, stopReason = :r, bootError = :r",
            ConditionExpression="instanceId = :iid AND #st = :running AND attribute_not_exists(readyAt)",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":stopping": {"S": "STOPPING"}, ":running": {"S": "RUNNING"},
                                       ":now": {"N": str(int(time.time()))}, ":r": {"S": reason},
                                       ":iid": {"S": instance_id}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    logger.warning("%s no arrancó (código %s): se termina", instance_id, code)
    force_terminate(instance_id)
    return True


def cancel_boot(user_id: str) -> bool | None:
    """El usuario cancela mientras Minecraft todavía arranca: se termina sin guardar.

    True si se canceló; None si el servidor ya estaba listo (se apaga normal, guardando);
    False si no había nada encendido.
    """
    now = int(time.time())
    try:
        res = dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET #st = :stopping, stopRequestedAt = :now, stopReason = :r",
            ConditionExpression="#st = :starting OR (#st = :running AND attribute_not_exists(readyAt))",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":stopping": {"S": "STOPPING"}, ":starting": {"S": "STARTING"},
                                       ":running": {"S": "RUNNING"}, ":now": {"N": str(now)},
                                       ":r": {"S": "cancelado por el usuario al arrancar"}},
            ReturnValues="ALL_NEW",
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None
    # Minecraft no abrió el mundo: el de S3 sigue intacto, no hay nada que guardar.
    # Sin instanceId todavía (la EC2 se está lanzando), server_start la termina al guardarlo
    instance_id = s(res["Attributes"], "instanceId")
    if instance_id:
        try:
            force_terminate(instance_id)
        except ClientError:
            # El estado ya es STOPPING: el taxímetro la vuelve a terminar en ~1 minuto
            logger.exception("No se pudo terminar %s al cancelar; lo reintenta el taxímetro", instance_id)
    return True


def force_terminate(instance_id: str) -> None:
    """Termina una instancia desde el backend.

    La plantilla trae DisableApiStop (una EC2 detenida seguiría cobrando disco) y AWS
    también bloquea TerminateInstances con esa protección: primero se quita y luego se
    termina. Desde dentro de la instancia (shutdown) no aplica, por eso el apagado normal
    nunca chocó con esto. IAM solo permite ambas cosas en instancias spawncloud:managed.
    """
    try:
        ec2.terminate_instances(InstanceIds=[instance_id])
        return
    except ClientError as err:
        code = err.response["Error"]["Code"]
        if code == "InvalidInstanceID.NotFound":
            return
        if code != "OperationNotPermitted":
            raise
    ec2.modify_instance_attribute(InstanceId=instance_id, DisableApiStop={"Value": False})
    try:
        ec2.terminate_instances(InstanceIds=[instance_id])
    except ClientError as err:
        if err.response["Error"]["Code"] != "InvalidInstanceID.NotFound":
            raise


def delete_idle_alarm(instance_id: str) -> None:
    # Una alarma huérfana cuesta centavos; no vale la pena romper el apagado por eso
    try:
        cloudwatch.delete_alarms(AlarmNames=[alarm_name(instance_id)])
    except ClientError:
        logger.exception("No se pudo borrar la alarma de %s", instance_id)
