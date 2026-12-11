"""POST /servidor/encender: lanza la EC2 con Minecraft.

Body (todo obligatorio salvo mode):
    {"plan": "basico", "idleMinutes": 30, "version": "26.3",
     "worldId": "<ULID>", "templateId": "<ULID>", "mode": "estable" | "economico"}

Respuestas: 202 encendiendo · 400 datos inválidos · 402 saldo insuficiente
(mínimo MIN_HOURS_TO_START horas del plan) · 404 mundo/plantilla no es del
usuario · 409 ya tiene un servidor · 503 EC2 no pudo lanzar (en modo económico:
no hay capacidad Spot en este momento).

Modos: estable = run_instances bajo demanda; economico = EC2 Fleet "instant" solo
Spot, entre varios tipos equivalentes y todas las subredes (price-capacity-optimized).
Si no hay Spot NO se cae a bajo demanda: falla y se le dice al usuario.

Pasos: marcar STARTING (condicional) -> lanzar -> guardar instanceId y
el puente INSTANCE#. El cobro no empieza aquí sino cuando EC2 reporta running
(server_ec2_events), aunque Minecraft todavía esté arrancando.
"""

import base64
import gzip
import json
import os
import random
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from common import (TABLE_NAME, cents_to_pesos, claims, mxn_cents, dynamodb, get_user_id, is_ulid, logger,
                    new_ulid, response)
from minecraft_settings import render as render_settings
from templates_common import get_template, template_settings
from minecraft_versions import VersionError, resolve_version
import modding
from worlds_common import (get_world, num as wnum, remember_email, world_key, world_loader, world_mods,
                           world_s3_key)
from servers_common import (
    MIN_HOURS_TO_START,
    MODES,
    PLANS,
    RUNNING_SHARD,
    ec2,
    force_terminate,
    get_balance,
    get_server,
    instance_key,
    plan_rate,
    s,
    server_key,
)

LAUNCH_TEMPLATE_ID = os.environ["LAUNCH_TEMPLATE_ID"]
# Versión fija (la de CloudFormation): el modo económico crea versiones temporales y
# "$Latest" podría apuntar a una de ellas por unos segundos
LAUNCH_TEMPLATE_VERSION = os.environ.get("LAUNCH_TEMPLATE_VERSION", "$Default")
SUBNET_IDS = os.environ["SUBNET_IDS"].split(",")
WORLDS_BUCKET = os.environ["WORLDS_BUCKET"]
REGION = os.environ.get("AWS_REGION", "us-east-1")
# Rol de las instancias: cada una solo puede subir a sessions/<ROLE_ID>:<su instanceId>/
GAME_ROLE_ID = os.environ.get("GAME_ROLE_ID", "")
URL_SECONDS = 3600  # la instancia descarga el mundo y los mods en sus primeros minutos

s3 = boto3.client("s3", region_name=REGION,
                  config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))

with open(os.path.join(os.path.dirname(__file__), "bootstrap.sh")) as f:
    BOOTSTRAP_TEMPLATE = f.read()

IDLE_OPTIONS = list(range(5, 61, 5))
FORGE_PLANS = ("medio", "alto")
REQUIRED_FIELDS = ("plan", "idleMinutes", "version", "worldId", "templateId")


def _parse_body(event) -> tuple[dict | None, list[str]]:
    """(datos, []) si el body es válido; (None, errores) si no. Junta todos los errores."""
    try:
        body = json.loads(event.get("body") or "")
    except (json.JSONDecodeError, TypeError):
        return None, ["El body debe ser JSON válido"]
    if not isinstance(body, dict):
        return None, ["El body debe ser un objeto JSON"]

    missing = [f for f in REQUIRED_FIELDS if f not in body or body[f] is None]
    if missing:
        return None, [f"Falta el campo obligatorio: {f}" for f in missing]

    errors = []
    plan_id, idle, version, world_id, template_id = (body[f] for f in REQUIRED_FIELDS)

    if not isinstance(plan_id, str) or plan_id not in PLANS:
        errors.append(f"plan inválido. Opciones: {', '.join(PLANS)}")

    # bool hereda de int (True == 1), por eso se descarta explícitamente
    if isinstance(idle, bool) or not isinstance(idle, int) or idle not in IDLE_OPTIONS:
        errors.append(f"idleMinutes debe ser un número entero de 5 a 60, en múltiplos de 5: "
                      f"{', '.join(map(str, IDLE_OPTIONS))}")

    # Aquí solo la forma; que exista lo revisa resolve_version contra Mojang
    if not isinstance(version, str) or not version.strip() or len(version) > 32:
        errors.append('version debe ser un texto como "26.3" o "latest"')

    if not isinstance(world_id, str) or not is_ulid(world_id):
        errors.append("worldId inválido")

    if not isinstance(template_id, str) or not is_ulid(template_id):
        errors.append("templateId inválido")

    mode = body.get("mode", "estable")
    if mode not in MODES:
        errors.append(f"mode inválido. Opciones: {', '.join(MODES)}")

    if errors:
        return None, errors
    return {"plan": plan_id, "mode": mode, "idleMinutes": idle,
            "version": version.strip(), "worldId": world_id, "templateId": template_id}, []


def _presigned(key: str) -> str:
    return s3.generate_presigned_url("get_object", Params={"Bucket": WORLDS_BUCKET, "Key": key},
                                     ExpiresIn=URL_SECONDS)


def _user_data(server_id: str, plan: dict, mc_version: str, world_url: str,
               settings: dict, loader: str = "vanilla", forge_version: str = "",
               mods_url: str = "", mode: str = "estable") -> str:
    # La plantilla del usuario va en base64 para que ningún texto suyo
    # (motd, nombres) termine interpretado por bash
    settings_b64 = base64.b64encode(json.dumps(settings).encode()).decode()
    values = {
        "__SERVER_ID__": server_id,
        # La instancia no tiene permiso de leer S3: el mundo y la lista de mods le
        # llegan como URLs prefirmadas de solo lectura que caducan en una hora
        "__WORLD_URL__": world_url,
        "__MODS_URL__": mods_url,
        "__LOADER__": loader,
        "__FORGE_VERSION__": forge_version,
        "__SESSION_PREFIX__": f"sessions/{GAME_ROLE_ID}",
        "__BUCKET__": WORLDS_BUCKET,
        "__REGION__": REGION,
        "__HEAP_MB__": str(plan["heapMb"]),
        "__MC_VERSION__": mc_version,
        "__SETTINGS_B64__": settings_b64,
        # spot: la instancia vigila el aviso de interrupción y guarda antes de que AWS la quite
        "__MARKET__": "spot" if mode == "economico" else "on-demand",
    }
    script = BOOTSTRAP_TEMPLATE
    for placeholder, value in values.items():
        script = script.replace(placeholder, value)
    return script


def user_data_bytes(script: str) -> bytes:
    # El user data tiene tope de 16 KB; cloud-init descomprime gzip solo
    return gzip.compress(script.encode(), mtime=0)


class NoSpotCapacity(Exception):
    """EC2 Fleet no consiguió ninguna instancia Spot por falta de capacidad."""


class SpotLaunchError(Exception):
    """EC2 Fleet rechazó la petición por otra razón (configuración, cuota): no es falta de capacidad."""


# Códigos de EC2 Fleet que sí significan "ahora no hay Spot" (lo demás es un error nuestro o de cuota)
CAPACITY_ERRORS = ("InsufficientInstanceCapacity", "InsufficientCapacity", "UnfulfillableCapacity",
                   "SpotMaxPriceTooLow", "InsufficientFreeAddressesInSubnet")


def _launch_spot(plan: dict, user_data: bytes, tags: list, token: str) -> str:
    """Una instancia Spot con EC2 Fleet (instant). Devuelve el instanceId.

    Fleet no acepta user data por llamada, así que va en una versión temporal de la
    plantilla (hereda todo de la versión fija) que se borra al terminar. Las etiquetas
    van ahí también: en una flota instant no se pueden etiquetar los volúmenes.
    """
    version = ec2.create_launch_template_version(
        LaunchTemplateId=LAUNCH_TEMPLATE_ID,
        SourceVersion=LAUNCH_TEMPLATE_VERSION,
        VersionDescription=f"spot {token}"[:255],
        LaunchTemplateData={
            "UserData": base64.b64encode(user_data).decode(),
            # La plantilla tiene DisableApiStop (bajo demanda: una EC2 detenida se termina), pero
            # AWS no lo acepta en Spot. Da igual: una Spot "one-time" no se puede detener.
            "DisableApiStop": False,
            "TagSpecifications": [{"ResourceType": "instance", "Tags": tags},
                                  {"ResourceType": "volume", "Tags": tags}],
        },
    )["LaunchTemplateVersion"]["VersionNumber"]
    try:
        res = ec2.create_fleet(
            Type="instant",
            ClientToken=token,
            LaunchTemplateConfigs=[{
                "LaunchTemplateSpecification": {"LaunchTemplateId": LAUNCH_TEMPLATE_ID, "Version": str(version)},
                # Cualquier tipo equivalente en cualquier zona: así casi siempre hay lugar
                "Overrides": [{"InstanceType": t, "SubnetId": sn}
                              for t in plan["spotTypes"] for sn in SUBNET_IDS],
            }],
            TargetCapacitySpecification={"TotalTargetCapacity": 1, "DefaultTargetCapacityType": "spot"},
            # El más barato entre los que tienen más capacidad libre (menos interrupciones)
            SpotOptions={"AllocationStrategy": "price-capacity-optimized",
                         "InstanceInterruptionBehavior": "terminate"},
        )
    finally:
        try:
            ec2.delete_launch_template_versions(LaunchTemplateId=LAUNCH_TEMPLATE_ID, Versions=[str(version)])
        except ClientError:
            logger.warning("No se pudo borrar la versión temporal %s de la plantilla", version)
    ids = [iid for group in res.get("Instances") or [] for iid in group.get("InstanceIds") or []]
    if not ids:
        errors = res.get("Errors") or []
        if not errors or any(e.get("ErrorCode") in CAPACITY_ERRORS for e in errors):
            logger.warning("Sin capacidad Spot: %s", errors)
            raise NoSpotCapacity()
        logger.error("EC2 Fleet rechazó el lanzamiento Spot: %s", errors)
        raise SpotLaunchError()
    return ids[0]


def _launch_on_demand(plan: dict, user_data: bytes, tags: list, token: str) -> str:
    res = ec2.run_instances(
        LaunchTemplate={"LaunchTemplateId": LAUNCH_TEMPLATE_ID, "Version": LAUNCH_TEMPLATE_VERSION},
        InstanceType=plan["instanceType"],
        SubnetId=random.choice(SUBNET_IDS),  # repartir entre AZ
        MinCount=1,
        MaxCount=1,
        UserData=user_data,
        ClientToken=token,  # un reintento de boto3 no lanza otra instancia
        TagSpecifications=[
            {"ResourceType": "instance", "Tags": tags},
            {"ResourceType": "volume", "Tags": tags},
        ],
    )
    return res["Instances"][0]["InstanceId"]


def _revert_starting(user_id: str) -> None:
    # Revierte el paso 1 para que el usuario pueda reintentar
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=server_key(user_id),
        UpdateExpression="SET #st = :stopped REMOVE runningShard",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":stopped": {"S": "STOPPED"}},
    )


def main(event, context):
    user_id = get_user_id(event)

    data, errors = _parse_body(event)
    if errors:
        return response(event, 400, {"error": "; ".join(errors), "errors": errors})
    plan_id = data["plan"]
    plan = PLANS[plan_id]
    mode = data["mode"]
    idle_minutes = data["idleMinutes"]
    requested_version = data["version"]
    world_id = data["worldId"]
    template_id = data["templateId"]

    # Revisiones de la más barata a la más cara

    server = get_server(user_id, consistent=True)
    status = s(server, "status", "STOPPED") if server else "STOPPED"
    if status != "STOPPED":
        return response(event, 409, {"error": f"Tu servidor ya está {status}", "status": status})

    # Las Lambdas programadas (copias, cobro de almacenamiento) no tienen token;
    # sacan el correo del perfil para avisar por SES
    remember_email(user_id, claims(event).get("email"))

    rate = plan_rate(plan, mode)
    min_cents = rate * MIN_HOURS_TO_START
    balance = get_balance(user_id)
    if balance < min_cents:
        hours = f"{MIN_HOURS_TO_START} hora{'' if MIN_HOURS_TO_START == 1 else 's'}"
        return response(event, 402, {
            "error": f"Saldo insuficiente: necesitas al menos {mxn_cents(min_cents)} "
                     f"para {hours} del plan {plan['name']}{' económico' if mode == 'economico' else ''}. Tienes {mxn_cents(balance)}.",
            "balance": cents_to_pesos(balance),
            "required": cents_to_pesos(min_cents),
        })

    # Mundo y plantilla se buscan bajo USER#<id>: los de otro usuario dan 404
    world = get_world(user_id, world_id)
    if not world:
        return response(event, 404, {"error": "Mundo no encontrado"})
    if wnum(world, "liveSizeBytes"):
        # La partida anterior terminó sin guardado final: su último autoguardado está en el
        # slot de seguridad y una partida nueva lo pisaría. El usuario decide primero.
        return response(event, 409, {
            "error": "Tu última partida en este mundo no terminó bien. En Mundos, recupera su último "
                     "guardado o descártalo antes de encender.",
            "code": "PENDING_RECOVERY",
        })

    loader = world_loader(world)
    if loader == "forge":
        if plan_id not in FORGE_PLANS:
            return response(event, 400, {"error": "Los mundos con Forge necesitan el plan Medio o Alto: "
                                                  "con 4 GB de RAM muchos mods no arrancan."})
    # La versión de Minecraft queda fija por mundo (se elige al crearlo; los mundos viejos
    # la fijan en su primer arranque): abrirlo con otra podría dañarlo
    fixed_version = s(world, "gameVersion") or s(world, "worldVersion")
    if fixed_version:
        if requested_version not in ("latest", fixed_version):
            return response(event, 400, {"error": f"Este mundo usa Minecraft {fixed_version}."})
        requested_version = fixed_version

    try:
        version = resolve_version(requested_version)
    except VersionError as err:
        return response(event, err.status, {"error": err.message})

    template = get_template(user_id, template_id)
    if not template:
        return response(event, 404, {"error": "Plantilla no encontrada"})
    template_name = s(template, "name")
    # Se toma la plantilla como está ahora; editarla después aplica a la siguiente sesión
    settings = render_settings(template_settings(template), version["releaseTime"])

    server_id = s(server, "serverId") if server else None
    server_id = server_id or new_ulid()
    now = int(time.time())

    # 1) STARTING. La condición se evalúa al escribir, así que con doble clic
    #    solo una petición pasa aunque las dos hayan leído STOPPED arriba
    try:
        dynamodb.update_item(
            TableName=TABLE_NAME,
            Key=server_key(user_id),
            UpdateExpression=(
                "SET #st = :starting, serverId = :sid, userId = :uid, #plan = :plan, #mode = :mode, "
                "rateCentsPerHour = :rate, idleMinutes = :idle, launchedAt = :now, "
                "chargedCents = :zero, runningShard = :shard, worldId = :wid, "
                "templateId = :tid, templateName = :tname "
                "REMOVE startedAt, instanceId, publicIp, stopRequestedAt, stopReason, lastBilledAt, readyAt, bootError, interruptedAt"
            ),
            ConditionExpression="attribute_not_exists(pk) OR #st = :stopped",
            ExpressionAttributeNames={"#st": "status", "#plan": "plan", "#mode": "mode"},  # palabras reservadas
            ExpressionAttributeValues={
                ":starting": {"S": "STARTING"}, ":stopped": {"S": "STOPPED"},
                ":sid": {"S": server_id}, ":uid": {"S": user_id}, ":plan": {"S": plan_id}, ":mode": {"S": mode},
                ":rate": {"N": str(rate)}, ":idle": {"N": str(idle_minutes)},
                ":now": {"N": str(now)}, ":zero": {"N": "0"}, ":shard": {"S": RUNNING_SHARD},
                ":wid": {"S": world_id},
                ":tid": {"S": template_id}, ":tname": {"S": template_name},
            },
        )
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return response(event, 409, {"error": "Tu servidor ya se está encendiendo"})
        raise

    # Lista de mods para la instancia (se guarda junto al mundo y se le pasa prefirmada)
    mods_url = ""
    if loader == "forge":
        mods_key = f"worlds/{user_id}/{world_id}/mods.json"
        s3.put_object(Bucket=WORLDS_BUCKET, Key=mods_key, ContentType="application/json",
                      Body=json.dumps(modding.manifest(world_mods(world))).encode())
        mods_url = _presigned(mods_key)
    # Mundo nuevo (nunca guardado): sin URL, la instancia genera uno
    world_url = _presigned(world_s3_key(user_id, world_id)) if wnum(world, "lastSavedAt") else ""

    # 2) EC2. spawncloud:managed es la etiqueta que exigen las políticas IAM
    #    para terminar o mandar comandos a una instancia
    tags = [
        {"Key": "Name", "Value": f"spawncloud-{server_id[-8:].lower()}"},
        {"Key": "spawncloud:managed", "Value": "true"},
        {"Key": "spawncloud:userId", "Value": user_id},
        {"Key": "spawncloud:serverId", "Value": server_id},
    ]
    user_data = user_data_bytes(_user_data(server_id, plan, version["id"], world_url, settings, loader,
                                           s(world, "forgeVersion") or "", mods_url, mode))
    token = f"{server_id}-{now}"
    try:
        if mode == "economico":
            instance_id = _launch_spot(plan, user_data, tags, token)
        else:
            instance_id = _launch_on_demand(plan, user_data, tags, token)
    except NoSpotCapacity:
        _revert_starting(user_id)
        return response(event, 503, {
            "error": "Por ahora no hay capacidad para el modo económico. "
                     "Intenta en unos minutos o enciende en modo estable.",
            "code": "NO_SPOT_CAPACITY",
        })
    except SpotLaunchError:
        _revert_starting(user_id)
        return response(event, 503, {"error": "No se pudo encender el servidor. Intenta de nuevo en unos minutos."})
    except ClientError as err:
        logger.error("No se pudo lanzar la EC2 para %s: %s", user_id, err)
        _revert_starting(user_id)
        # El código de AWS se queda en logs; al usuario un mensaje genérico
        code = err.response["Error"]["Code"]
        msg = ("Por ahora no es posible preparar un servidor con este plan. "
               "Intenta con otro plan o en unos minutos."
               if "Capacity" in code else
               "No se pudo encender el servidor. Intenta de nuevo en unos minutos.")
        return response(event, 503, {"error": msg})


    # 3) instanceId y el puente INSTANCE# van juntos: son las dos direcciones
    #    del mismo enlace y no deben quedar a medias
    dynamodb.transact_write_items(TransactItems=[
        {"Update": {
            "TableName": TABLE_NAME, "Key": server_key(user_id),
            "UpdateExpression": "SET instanceId = :iid",
            "ExpressionAttributeValues": {":iid": {"S": instance_id}},
        }},
        {"Update": {
            # Versión con la que se abrió; un mundo sin versión fija queda con esta
            "TableName": TABLE_NAME, "Key": world_key(user_id, world_id),
            "UpdateExpression": "SET worldVersion = :wv, gameVersion = if_not_exists(gameVersion, :wv)",
            "ExpressionAttributeValues": {":wv": {"S": version["id"]}},
        }},
        {"Put": {
            "TableName": TABLE_NAME,
            # worldId: world_saved sabe a qué mundo van los guardados de esta instancia
            "Item": {**instance_key(instance_id), "userId": {"S": user_id}, "worldId": {"S": world_id},
                     "serverId": {"S": server_id}, "createdAt": {"N": str(now)}},
        }},
    ])

    # Si el usuario canceló mientras se lanzaba la EC2 (antes de guardar su instanceId),
    # cancel_boot no tenía qué terminar: se termina aquí, ya con el enlace guardado
    after = get_server(user_id, consistent=True)
    if after and s(after, "status") == "STOPPING":
        logger.info("Arranque de %s cancelado mientras se lanzaba %s: se termina", user_id, instance_id)
        try:
            force_terminate(instance_id)
        except ClientError:
            logger.exception("No se pudo terminar %s; el taxímetro lo reintenta", instance_id)

    # 4) La inactividad la vigila el taxímetro cada minuto (server_meter._idle_instances):
    #    cuenta desde que la EC2 está running, así el tiempo de arranque también cuenta.

    logger.info("Servidor %s de %s lanzado: %s, %s (%s), Minecraft %s, idle %s min",
                server_id, user_id, instance_id, plan_id, mode, version["id"], idle_minutes)

    return response(event, 202, {
        "status": "STARTING",
        "plan": plan_id,
        "mode": mode,
        "version": version["id"],
        "worldId": world_id,
        "templateId": template_id,
        "idleMinutes": idle_minutes,
        "message": "Encendiendo tu servidor. Tarda unos 2 a 4 minutos.",
    })
