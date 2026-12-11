"""Taxímetro: corre cada minuto (EventBridge Scheduler).

Primero termina cualquier instancia nuestra que haya quedado detenida (respaldo
de server_ec2_events). Luego, para cada servidor del RunningIndex:

    1. cobra el tiempo desde que la EC2 está running (el arranque también se cobra)
    2. si se acabó el saldo, guarda y apaga
    2b. si nadie ha jugado en idleMinutes (contando desde que encendió la EC2, así
        que el arranque también cuenta), apaga: guardando si ya estaba listo, sin
        guardar si ni siquiera terminó de arrancar
    3. si está RUNNING sin IP, la vuelve a leer
    3b. si está RUNNING pero Minecraft aún no responde: lo marca listo en cuanto llega
        ServerAlive, o lo cancela si llega BootFailed o pasa BOOT_TIMEOUT_SECONDS
    4. si ya estaba listo y dejó de mandar ServerAlive (cada 5 min), guarda y apaga
    5. si lleva más de STOP_GRACE_SECONDS en STOPPING (CANCEL_GRACE_SECONDS si nunca
       estuvo listo: no hay nada que guardar), termina a la fuerza
    6. si sigue en STARTING: recupera un evento running perdido, o cancela
       si no arrancó en START_TIMEOUT_SECONDS

Cada servidor va en su propio try: un error en uno no deja sin cobrar a los demás.
"""

import time

from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError

from common import TABLE_NAME, dynamodb, logger
from server_ec2_events import _on_running
from servers_common import (
    BOOT_TIMEOUT_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    RUNNING_INDEX,
    RUNNING_SHARD,
    START_TIMEOUT_SECONDS,
    CANCEL_GRACE_SECONDS,
    STOP_GRACE_SECONDS,
    bill_server,
    boot_signals,
    cloudwatch,
    ec2,
    fail_boot,
    force_terminate,
    mark_ready,
    request_stop,
    server_key,
)

_des = TypeDeserializer()


def _running_servers() -> list[dict]:
    """Todos los servidores con EC2 viva, ya deserializados (números como Decimal)."""
    items, start_key = [], None
    while True:
        kwargs = {
            "TableName": TABLE_NAME,
            "IndexName": RUNNING_INDEX,
            "KeyConditionExpression": "runningShard = :r",
            "ExpressionAttributeValues": {":r": {"S": RUNNING_SHARD}},
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        res = dynamodb.query(**kwargs)
        items += [{k: _des.deserialize(v) for k, v in i.items()} for i in res.get("Items", [])]
        start_key = res.get("LastEvaluatedKey")
        if not start_key:
            return items


def _terminate_stopped() -> int:
    """Termina instancias nuestras en stopping/stopped. Devuelve cuántas."""
    ids = []
    paginator = ec2.get_paginator("describe_instances")
    for page in paginator.paginate(Filters=[
        {"Name": "tag:spawncloud:managed", "Values": ["true"]},
        {"Name": "instance-state-name", "Values": ["stopping", "stopped"]},
    ]):
        for reservation in page["Reservations"]:
            ids += [i["InstanceId"] for i in reservation["Instances"]]
    for instance_id in ids:
        logger.warning("Barrido: %s estaba detenida, se termina", instance_id)
        force_terminate(instance_id)
    return len(ids)


def _fill_ip(user_id: str, instance_id: str) -> bool:
    inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
    ip = inst.get("PublicIpAddress")
    if not ip:
        return False
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME, Key=server_key(user_id),
            UpdateExpression="SET publicIp = :ip",
            ConditionExpression="instanceId = :iid AND attribute_not_exists(publicIp)",
            ExpressionAttributeValues={":ip": {"S": ip}, ":iid": {"S": instance_id}},
        )
        return True
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False


def _silent_instances(servers: list[dict], now: int) -> set[str]:
    """Servidores ya listos que dejaron de publicar ServerAlive en la ventana.

    ServerAlive solo se publica si Minecraft responde por RCON, así que un proceso
    Java vivo pero colgado (o un Forge que se cayó con un mod) cuenta como silencio.
    Una sola llamada a GetMetricData para hasta 500 instancias.
    """
    # Solo los que ya arrancaron: el arranque lo vigila _check_boots
    candidates = [s["instanceId"] for s in servers
                  if s.get("status") == "RUNNING" and s.get("instanceId") and "readyAt" in s
                  and int(s["readyAt"]) + HEARTBEAT_TIMEOUT_SECONDS < now]
    silent = set()
    for i in range(0, len(candidates), 500):  # límite de GetMetricData
        chunk = candidates[i:i + 500]
        res = cloudwatch.get_metric_data(
            # +60 para incluir el minuto en curso (now viene truncado a segundos)
            StartTime=now - HEARTBEAT_TIMEOUT_SECONDS, EndTime=now + 60,
            MetricDataQueries=[{
                # El Id no admite guiones (i-0abc...), así que se usa la posición
                "Id": f"m{n}", "ReturnData": True,
                "MetricStat": {
                    "Metric": {"Namespace": "SpawnCloud", "MetricName": "ServerAlive",
                               "Dimensions": [{"Name": "InstanceId", "Value": iid}]},
                    "Period": 60, "Stat": "Maximum",
                },
            } for n, iid in enumerate(chunk)],
        )
        # "m3" -> chunk[3]
        reported = {chunk[int(r["Id"][1:])] for r in res["MetricDataResults"] if r["Timestamps"]}
        # Se resta en vez de buscar vacíos: si un resultado no vuelve, cuenta como callado
        silent |= set(chunk) - reported
    return silent


def _idle_instances(servers: list[dict], now: int) -> set[str]:
    """Servidores sin jugadores durante sus idleMinutes, contando desde que encendió la EC2.

    Un minuto sin dato de PlayerCount (arrancando, o Minecraft colgado) cuenta como
    0 jugadores: así un arranque largo también consume el tiempo de inactividad.
    """
    candidates = [s for s in servers
                  if s.get("status") == "RUNNING" and s.get("instanceId") and "startedAt" in s
                  and int(s["startedAt"]) + int(s.get("idleMinutes", 30)) * 60 <= now]
    idle = set()
    for i in range(0, len(candidates), 500):
        chunk = candidates[i:i + 500]
        longest = max(int(s.get("idleMinutes", 30)) for s in chunk) * 60
        res = cloudwatch.get_metric_data(
            StartTime=now - longest, EndTime=now + 60,
            MetricDataQueries=[{
                "Id": f"m{n}", "ReturnData": True,
                "MetricStat": {"Metric": {"Namespace": "SpawnCloud", "MetricName": "PlayerCount",
                                          "Dimensions": [{"Name": "InstanceId", "Value": s["instanceId"]}]},
                               "Period": 60, "Stat": "Maximum"},
            } for n, s in enumerate(chunk)],
        )
        seen = {}
        for r in res["MetricDataResults"]:
            seen[int(r["Id"][1:])] = list(zip(r["Timestamps"], r["Values"]))
        for n, s in enumerate(chunk):
            window_start = now - int(s.get("idleMinutes", 30)) * 60
            played = any(v > 0 and ts.timestamp() >= window_start - 60 for ts, v in seen.get(n, []))
            if not played:
                idle.add(s["instanceId"])
    return idle


def _check_boots(servers: list[dict], now: int) -> dict:
    """RUNNING sin readyAt: ¿ya respondió Minecraft, falló o se tardó demasiado?"""
    booting = [s for s in servers if s.get("status") == "RUNNING" and s.get("instanceId")
               and "readyAt" not in s and "startedAt" in s]
    result = {"ready": 0, "bootFailed": 0}
    if not booting:
        return result
    since = min(int(s["startedAt"]) for s in booting) - 60
    signals = boot_signals([s["instanceId"] for s in booting], since, now)
    for srv in booting:
        user_id, iid = srv["pk"].removeprefix("USER#"), srv["instanceId"]
        sig = signals.get(iid) or {}
        try:
            if sig.get("alive"):
                result["ready"] += mark_ready(user_id, iid, sig["alive"])
            elif sig.get("failed"):
                result["bootFailed"] += fail_boot(user_id, iid, sig["failed"])
            elif int(srv["startedAt"]) + BOOT_TIMEOUT_SECONDS < now:
                result["bootFailed"] += fail_boot(user_id, iid, 5)
        except Exception:
            logger.exception("Error revisando el arranque de %s", iid)
    return result


def main(event, context):
    # Scheduler manda {}; si algún día llegara otra cosa, no tronar
    event = event if isinstance(event, dict) else {}
    now = int(time.time())

    try:
        swept = _terminate_stopped()
    except Exception:
        swept = 0
        logger.exception("Error en el barrido de instancias detenidas")

    servers = _running_servers()
    if not servers:
        return {"running": 0, "sweptStopped": swept}

    summary = {"running": len(servers), "sweptStopped": swept, "chargedCents": 0, "stoppedNoBalance": 0,
               "forcedTerminate": 0, "startTimeout": 0, "silentStopped": 0, "errors": 0}

    # Inactividad: cada minuto
    idle = set()
    try:
        idle = _idle_instances(servers, now)
    except Exception:
        logger.exception("No se pudo revisar la inactividad de los servidores")

    # Arranques: cada minuto, para que la página pase a "listo" pronto
    try:
        summary.update(_check_boots(servers, now))
    except Exception:
        logger.exception("No se pudo revisar el arranque de los servidores")

    # Latido solo en minutos múltiplos de 5. checkHeartbeat lo fuerza en pruebas
    silent = set()
    if event.get("checkHeartbeat") or (now // 60) % 5 == 0:
        try:
            silent = _silent_instances(servers, now)
        except Exception:
            logger.exception("No se pudo revisar el latido de los servidores")

    for srv in servers:
        user_id = srv["pk"].removeprefix("USER#")
        status = srv.get("status")
        instance_id = srv.get("instanceId")
        try:
            # 1-2. Cobro; bill_server relee de la tabla, el índice puede venir atrasado
            if "startedAt" in srv:
                bill = bill_server(user_id, now)
                summary["chargedCents"] += bill["charged"]
                if bill["exhausted"] and status in ("STARTING", "RUNNING"):
                    if request_stop(user_id, "saldo agotado"):
                        summary["stoppedNoBalance"] += 1

            # 2b. Sin jugadores (el arranque cuenta)
            if instance_id in idle and status == "RUNNING":
                minutes = int(srv.get("idleMinutes", 30))
                if "readyAt" in srv:
                    if request_stop(user_id, f"{minutes} min sin jugadores"):
                        summary["idleStopped"] = summary.get("idleStopped", 0) + 1
                elif fail_boot(user_id, instance_id, 6):
                    summary["idleStopped"] = summary.get("idleStopped", 0) + 1
                continue

            # 3. IP que no se pudo leer al arrancar
            if status == "RUNNING" and instance_id and not srv.get("publicIp"):
                if _fill_ip(user_id, instance_id):
                    summary["ipRecovered"] = summary.get("ipRecovered", 0) + 1

            # 4. Sin latido: primero se intenta apagar guardando
            if instance_id in silent and status == "RUNNING":
                logger.warning("%s dejó de mandar ServerAlive: se apaga", instance_id)
                if request_stop(user_id, "el servidor dejó de responder"):
                    summary["silentStopped"] += 1

            # 5. El apagado normal no terminó (instancia colgada, SSM no llegó)
            # Si Minecraft nunca estuvo listo no hay mundo que guardar: se espera mucho menos
            grace = STOP_GRACE_SECONDS if srv.get("readyAt") else CANCEL_GRACE_SECONDS
            if (status == "STOPPING" and instance_id
                    and int(srv.get("stopRequestedAt", now)) + grace < now):
                logger.warning("Apagado de %s atorado: se termina a la fuerza", instance_id)
                force_terminate(instance_id)
                summary["forcedTerminate"] += 1

            # 6a. Ya corre pero el evento running se perdió: se usa LaunchTime
            #     para que el cobro empiece desde el arranque real
            if status == "STARTING" and "startedAt" not in srv and instance_id:
                inst = ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0]
                if inst["State"]["Name"] == "running":
                    _on_running(user_id, instance_id, int(inst["LaunchTime"].timestamp()))
                    summary["recoveredStart"] = summary.get("recoveredStart", 0) + 1
                    continue

            # 6b. Nunca arrancó; como no tiene startedAt no se le cobró nada
            if (status == "STARTING" and "startedAt" not in srv
                    and int(srv.get("launchedAt", now)) + START_TIMEOUT_SECONDS < now):
                logger.warning("%s no arrancó en 15 min: se cancela", instance_id)
                request_stop(user_id, "no arrancó a tiempo")
                if instance_id:
                    force_terminate(instance_id)
                summary["startTimeout"] += 1
        except Exception:
            summary["errors"] += 1
            logger.exception("Error en el taxímetro para %s", user_id)

    # Corre 1440 veces al día: solo se loguea si pasó algo
    if (summary["chargedCents"] or summary["errors"] or summary["stoppedNoBalance"] or swept or silent
            or summary.get("ready") or summary.get("bootFailed") or summary.get("idleStopped")):
        logger.info("Taxímetro: %s", summary)
    return summary
