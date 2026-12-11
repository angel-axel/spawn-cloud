"""Eventos de EC2 (EventBridge): cambios de estado y avisos de interrupción Spot.

    running                         -> startedAt (arranca el cobro), IP, RUNNING
    shutting-down / terminated      -> cobro final al segundo, STOPPED, limpieza
    stopping / stopped              -> además se termina la instancia: una EC2
                                       detenida sigue pagando disco (pasa si AWS
                                       la detiene por mantenimiento)

EC2 Spot Instance Interruption Warning -> STOPPING con interruptedAt (la página
                                          avisa que AWS reclamó la máquina; la
                                          instancia guarda el mundo por su cuenta)

El evento solo trae el ID de la instancia, así que el dueño se busca con el
puente INSTANCE#. Instancias sin puente que no son nuestras se ignoran.
"""

from datetime import datetime

from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger
from servers_common import (
    BRIDGE_TTL_SECONDS,
    bill_server,
    delete_idle_alarm,
    ec2,
    force_terminate,
    instance_key,
    mark_interrupted,
    server_key,
    user_for_instance,
)

STOP_STATES = {"stopping", "stopped"}
END_STATES = {"shutting-down", "terminated"} | STOP_STATES


def _event_ts(event) -> int:
    # "2026-12-05T14:30:40Z" -> epoch. El replace es para Python < 3.11
    return int(datetime.fromisoformat(event["time"].replace("Z", "+00:00")).timestamp())


def _on_running(user_id: str, instance_id: str, ts: int) -> None:
    # La IP pública no existe hasta que la instancia arranca
    ip = None
    try:
        res = ec2.describe_instances(InstanceIds=[instance_id])
        ip = res["Reservations"][0]["Instances"][0].get("PublicIpAddress")
    except (ClientError, IndexError, KeyError):
        # Sigue sin IP; el taxímetro la vuelve a intentar
        logger.exception("No se pudo leer la IP de %s", instance_id)

    values = {":ts": {"N": str(ts)}, ":iid": {"S": instance_id}}
    # if_not_exists: un evento repetido no mueve la hora de inicio
    expr = "SET startedAt = if_not_exists(startedAt, :ts)"
    if ip:
        expr += ", publicIp = :ip"
        values[":ip"] = {"S": ip}
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=server_key(user_id),
        UpdateExpression=expr, ConditionExpression="instanceId = :iid",
        ExpressionAttributeValues=values,
    )
    # Va aparte porque tiene otra condición: si el usuario ya pidió apagar
    # (STOPPING) no se regresa a RUNNING, pero el startedAt sí se necesita
    # para cobrar ese tiempo
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET #st = :running",
            ConditionExpression="instanceId = :iid AND #st = :starting",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":running": {"S": "RUNNING"},
                                       ":starting": {"S": "STARTING"}, ":iid": {"S": instance_id}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    logger.info("Servidor de %s en marcha: %s (%s)", user_id, instance_id, ip)


def _on_end(user_id: str, instance_id: str, ts: int) -> None:
    # Cobro final con la hora del evento, no la de ejecución: si EventBridge
    # entrega tarde, el usuario no paga el retraso. Debe ir antes de quitar
    # runningShard, porque después el taxímetro ya no ve el servidor
    bill = bill_server(user_id, ts)
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression=(
                "SET #st = :stopped, lastSessionCents = chargedCents, stoppedAt = :ts "
                "REMOVE runningShard, instanceId, publicIp, startedAt, stopRequestedAt, readyAt"
            ),
            ConditionExpression="instanceId = :iid",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={":stopped": {"S": "STOPPED"}, ":ts": {"N": str(ts)},
                                       ":iid": {"S": instance_id}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        # Normal: AWS manda shutting-down y luego terminated; el segundo ya no encuentra nada
        logger.info("%s ya estaba cerrado", instance_id)
    delete_idle_alarm(instance_id)
    # El puente no se borra: el guardado final puede llegar a S3 (world_saved) después
    # de este evento y lo necesita para saber de qué mundo es. DynamoDB lo borra solo (TTL)
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=instance_key(instance_id),
            UpdateExpression="SET endedAt = :ts, expiresAt = :exp",
            ConditionExpression="attribute_exists(pk)",
            ExpressionAttributeValues={":ts": {"N": str(ts)}, ":exp": {"N": str(ts + BRIDGE_TTL_SECONDS)}},
        )
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    logger.info("Servidor de %s apagado (%s). Cobro final: %s centavos",
                user_id, instance_id, bill["charged"])


def _is_ours(instance_id: str) -> bool:
    """Revisa la etiqueta directo en EC2; se usa cuando no hay puente.

    Ante cualquier error responde False: es preferible no tocar una
    instancia que terminar una ajena. Los respaldos del taxímetro cubren
    el caso de que sí fuera nuestra.
    """
    try:
        res = ec2.describe_instances(InstanceIds=[instance_id])
        tags = res["Reservations"][0]["Instances"][0].get("Tags", [])
        return any(t["Key"] == "spawncloud:managed" and t["Value"] == "true" for t in tags)
    except (ClientError, IndexError, KeyError):
        return False


SPOT_WARNING = "EC2 Spot Instance Interruption Warning"


def main(event, context):
    detail = event.get("detail") or {}
    instance_id = detail.get("instance-id")
    if event.get("detail-type") == SPOT_WARNING:
        user_id = user_for_instance(instance_id) if instance_id else None
        if not user_id:
            return {"ignored": "aviso Spot de una instancia ajena"}
        mark_interrupted(user_id, instance_id, _event_ts(event))
        return {"ok": True, "interrupted": instance_id}
    state = detail.get("state")
    if not instance_id or not state:
        return {"ignored": "evento sin datos"}

    user_id = user_for_instance(instance_id)

    # Si falla, la excepción hace que EventBridge reintente
    if state in STOP_STATES and (user_id or _is_ours(instance_id)):
        logger.warning("%s quedó %s: se termina", instance_id, state)
        force_terminate(instance_id)

    if not user_id:
        # En running sin puente es una carrera con server_start: el evento llegó
        # antes que la transacción. Se falla a propósito para que EventBridge
        # reintente. En estados finales sin puente la sesión ya se cerró.
        if state == "running" and _is_ours(instance_id):
            raise RuntimeError(f"{instance_id} es de Spawn Cloud pero aún no está registrada")
        return {"ignored": f"{instance_id} no es de Spawn Cloud"}

    ts = _event_ts(event)
    if state == "running":
        _on_running(user_id, instance_id, ts)
    elif state in END_STATES:
        _on_end(user_id, instance_id, ts)
    return {"ok": True, "state": state}
