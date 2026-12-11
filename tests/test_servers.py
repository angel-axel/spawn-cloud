"""Pruebas del ciclo de vida del servidor: encender, cobrar y apagar.

EC2, CloudWatch, SSM y DynamoDB se simulan con moto.

Cubre: validación del body de /servidor/encender, saldo mínimo, user data,
alarma de inactividad (de 5 a 60 minutos), taxímetro, eventos de EC2 y
apagado (manual, por inactividad o por saldo).

Uso: python tests/test_servers.py
"""
import base64
import gzip
import json
import os
import sys
import time
from datetime import datetime, timezone

import boto3
from moto import mock_aws

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey",
    "WORLDS_BUCKET": "mundos-test", "MC_VERSION": "latest", "GAME_ROLE_ID": "AROATESTROLEID",
})
LAMBDAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")
for _d in ("shared/python", "recharges", "server", "worlds", "templates", "modpacks"):
    sys.path.insert(0, os.path.join(LAMBDAS, _d))

passed = 0
def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1
    print("OK -", msg)


@mock_aws
def run():
    ddb = boto3.client("dynamodb")
    ddb.create_table(
        TableName="spawncloud",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"},
            {"AttributeName": "runningShard", "AttributeType": "S"}, {"AttributeName": "launchedAt", "AttributeType": "N"},
        ],
        GlobalSecondaryIndexes=[{
            "IndexName": "RunningIndex",
            "KeySchema": [{"AttributeName": "runningShard", "KeyType": "HASH"},
                          {"AttributeName": "launchedAt", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"},
        }],
        BillingMode="PAY_PER_REQUEST",
    )
    ec2c = boto3.client("ec2")
    vpc = ec2c.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnet = ec2c.create_subnet(VpcId=vpc, CidrBlock="10.0.0.0/24")["Subnet"]["SubnetId"]
    ami = ec2c.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    lt = ec2c.create_launch_template(LaunchTemplateName="spawncloud-minecraft",
        LaunchTemplateData={"ImageId": ami})["LaunchTemplate"]["LaunchTemplateId"]
    os.environ["LAUNCH_TEMPLATE_ID"] = lt
    os.environ["SUBNET_IDS"] = subnet
    cw = boto3.client("cloudwatch")

    import servers_common as sc
    import server_start as encender
    import server_stop as apagar
    import server_status as estado
    import server_ec2_events as eventos
    import server_meter as taximetro
    import minecraft_versions as mv

    # --- Lista de versiones de Mojang simulada (sin internet) ---
    FAKE = {
        "latest": {"release": "1.21.4", "snapshot": "25w01a"},
        "versions": [
            {"id": "25w01a", "type": "snapshot", "url": "u/25w01a", "releaseTime": "2025-01-02T00:00:00+00:00"},
            {"id": "1.21.4", "type": "release", "url": "u/1.21.4", "releaseTime": "2024-12-03T00:00:00+00:00"},
            {"id": "1.20.1", "type": "release", "url": "u/1.20.1", "releaseTime": "2023-06-12T00:00:00+00:00"},
            {"id": "1.12.2", "type": "release", "url": "u/1.12.2", "releaseTime": "2017-09-18T00:00:00+00:00"},
            {"id": "c0.0.11a", "type": "old_alpha", "url": "u/c0", "releaseTime": "2009-05-17T00:00:00+00:00"},
            {"id": "1.0", "type": "release", "url": "u/1.0", "releaseTime": "2011-11-17T00:00:00+00:00"},
        ],
    }
    DETAILS = {
        "u/1.21.4": {"downloads": {"server": {"url": "x"}}, "javaVersion": {"majorVersion": 21}},
        "u/1.20.1": {"downloads": {"server": {"url": "x"}}, "javaVersion": {"majorVersion": 17}},
        "u/1.12.2": {"downloads": {"server": {"url": "x"}}, "javaVersion": {"majorVersion": 8}},
        "u/1.0": {"downloads": {}},
    }
    mojang = {"down": False, "calls": 0}
    def fake_fetch(url):
        mojang["calls"] += 1
        if mojang["down"]:
            raise mv.urllib.error.URLError("sin red")
        return FAKE if url == mv.MANIFEST_URL else DETAILS[url]
    mv._fetch_json = fake_fetch

    def set_balance(uid, cents):
        ddb.put_item(TableName="spawncloud", Item={"pk": {"S": f"USER#{uid}"}, "sk": {"S": "PROFILE"},
                                                "balanceCents": {"N": str(cents)}})

    def srv(uid):
        return ddb.get_item(TableName="spawncloud", Key=sc.server_key(uid), ConsistentRead=True).get("Item")

    def set_srv(uid, **fields):
        expr = "SET " + ", ".join(f"#{k} = :{k}" for k in fields)
        ddb.update_item(TableName="spawncloud", Key=sc.server_key(uid), UpdateExpression=expr,
                        ExpressionAttributeNames={f"#{k}": k for k in fields},
                        ExpressionAttributeValues={f":{k}": ({"N": str(v)} if isinstance(v, int) else {"S": v})
                                                   for k, v in fields.items()})

    def user_event(uid, body=None):
        return {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}},
                "headers": {"origin": "https://app.test"},
                "body": json.dumps(body) if body is not None else None}

    def ec2_event(instance_id, state, ts=None):
        t = datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"time": t, "detail": {"instance-id": instance_id, "state": state}}

    def body(r):
        return json.loads(r["body"])

    import worlds_common as mc
    import worlds_api as wapi
    def world_of(uid):
        ws = mc.list_worlds(uid)
        if ws:
            return ws[0]["sk"]["S"].removeprefix("WORLD#")
        # Cada mundo fija su versión al crearse; u1 juega con 1.20.1 en estas pruebas
        return wapi.create_world(uid, {"name": "Mi mundo", **({"version": "1.20.1"} if uid == "u1" else {})})["worldId"]

    import templates_api as tapi
    def template_of(uid):
        ts = tapi.list_templates(uid)
        if ts:
            return ts[0]["sk"]["S"].removeprefix("TEMPLATE#")
        return tapi.create(uid, {"name": "Normal", "settings": {}})["templateId"]

    DROP = object()
    def start(uid, **fields):
        """Encender con un body COMPLETO; se puede cambiar o quitar (DROP) cualquier campo."""
        b = {"plan": "basico", "idleMinutes": 30, "version": "latest", "worldId": DROP, "templateId": DROP}
        b.update(fields)
        if "worldId" not in fields:
            b["worldId"] = world_of(uid)
        if "templateId" not in fields:
            b["templateId"] = template_of(uid)
        b = {k: v for k, v in b.items() if v is not DROP}
        return encender.main(user_event(uid, b), None)

    # ---------------- bootstrap.sh ----------------
    import minecraft_settings as msettings
    script = encender._user_data("01SERVERIDXXXXXXXXXXXXXXXX", sc.PLANS["medio"], "1.20.1",
                                 "https://mundos-test.s3.amazonaws.com/w?firma", msettings.render({}, 0))
    check("__" not in script.replace("__name__", ""), "bootstrap: no quedan marcadores __X__ sin reemplazar")
    check('HEAP_MB="5632"' in script and 'BUCKET="mundos-test"' in script and 'MC_VERSION="1.20.1"' in script
          and 'WORLD_URL="https://mundos-test.s3.amazonaws.com/w?firma"' in script
          and 'SESSION_PREFIX="sessions/AROATESTROLEID"' in script and 'LOADER="vanilla"' in script,
          "bootstrap: valores del plan, bucket, versión, URL del mundo y carpeta de la sesión")
    forge_script = encender._user_data("01SERVERIDXXXXXXXXXXXXXXXX", sc.PLANS["medio"], "1.20.1", "",
                                       msettings.render({}, 0), "forge", "47.3.0", "https://x/mods.json?f")
    check('LOADER="forge"' in forge_script and 'FORGE_VERSION="47.3.0"' in forge_script
          and 'MODS_URL="https://x/mods.json?f"' in forge_script and 'WORLD_URL=""' in forge_script,
          "bootstrap Forge: versión de Forge y lista de mods; mundo nuevo sin URL")
    check('java-1.8.0-amazon-corretto-headless' in script, "bootstrap: sabe instalar Java 8 para versiones viejas")

    # ---------------- versiones de Minecraft ----------------
    check(mv.resolve_version("latest")["id"] == "1.21.4" and mv.resolve_version("")["id"] == "1.21.4",
          "'latest' o vacío -> versión estable más reciente (1.21.4)")
    check(mv.resolve_version("1.12.2")["javaMajor"] == 8, "1.12.2 existe y pide Java 8")
    for bad, msg_part, why in [
        ("1.99.9", "no existe", "versión inexistente"),
        ("25w01a", "prueba", "snapshot"),
        ("c0.0.11a", "prueba", "alpha vieja"),
        ("1.0", "no tiene servidor", "versión sin server.jar"),
        ("1.21; rm -rf /", "Formato", "texto peligroso"),
    ]:
        try:
            mv.resolve_version(bad); check(False, why)
        except mv.VersionError as e:
            check(msg_part in e.message and e.status == 400, f"versión rechazada ({why}): {e.message}")
    calls = mojang["calls"]
    mv.resolve_version("1.20.1")
    check(mojang["calls"] == calls + 1, "la lista de Mojang se guarda en caché (solo se pide el detalle)")
    check(mv.recent_releases() == ["1.21.4", "1.20.1", "1.12.2", "1.0"],
          "lista completa de versiones oficiales para la página (sin snapshots ni alphas)")
    ud = encender.user_data_bytes(script)
    check(len(ud) < 16 * 1024 and gzip.decompress(ud).decode() == script,
          f"bootstrap comprimido cabe en user data ({len(ud)} bytes < 16 KB)")
    check("spawncloud-boot-watch.service" in script and "ServerAlive" in script and "BootFailed" in script
          and "spawncloud-alive.timer" in script and "OnUnitActiveSec=5min" in script,
          "la instancia vigila el arranque y publica ServerAlive cada 5 min")
    check(len(encender.user_data_bytes(forge_script)) < 16 * 1024, "bootstrap de Forge también cabe")
    # boot-watch.py: un error fatal con Java vivo (systemd "active") se detecta sin esperar 25 min
    import tempfile, os as _os
    bw = script.split("cat > \"$APP_DIR/boot-watch.py\" <<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
    bw_defs = bw.split("deadline = ", 1)[0]
    with tempfile.TemporaryDirectory() as mcdir:
        _os.makedirs(f"{mcdir}/logs")
        _os.environ["MC_DIR"] = mcdir
        g = {}
        exec(bw_defs, g)
        open(f"{mcdir}/logs/latest.log", "w").write("[main/INFO] Loading mods\n")
        check(not g["fatal_in_log"](), "boot-watch: un log normal no es fatal")
        open(f"{mcdir}/logs/latest.log", "a").write(
            "[main/ERROR] [net.minecraft.resources.RegistryDataLoader/]: Registry loading errors:\n"
            "java.lang.IllegalStateException: Unbound values in registry ResourceKey[minecraft:root / "
            "minecraft:worldgen/structure]: [echovoids:green_ruins_1]\n")
        check(g["fatal_in_log"]() and g["reason"]() == 1,
              "boot-watch: registro sin cargar (mod que usa otro que falta) -> falla ya, código 1 (dependencias)")
        del _os.environ["MC_DIR"]

    # ---------------- encender: validaciones ----------------
    set_balance("u1", 249)
    # todos los campos son obligatorios
    for field in ("plan", "idleMinutes", "version", "worldId", "templateId"):
        r = start("u1", **{field: DROP})
        check(r["statusCode"] == 400 and f"Falta el campo obligatorio: {field}" in body(r)["errors"],
              f"sin {field} -> 400 (no hay valor por defecto)")
    r = start("u1", plan=None)
    check(r["statusCode"] == 400 and "plan" in body(r)["error"], "plan: null cuenta como faltante -> 400")
    r = encender.main(user_event("u1", {}), None)
    check(r["statusCode"] == 400 and len(body(r)["errors"]) == 5, "body vacío -> 400 con los 5 campos faltantes")
    for raw, why in [(None, "sin body"), ("no es json", "JSON roto"), ("[1, 2]", "lista en vez de objeto")]:
        ev = user_event("u1"); ev["body"] = raw
        check(encender.main(ev, None)["statusCode"] == 400, f"{why} -> 400")
    # tipos y opciones válidas
    for kwargs, why in [
        ({"plan": "gigante"}, "plan inexistente"),
        ({"plan": 1}, "plan numérico"),
        ({"idleMinutes": 3}, "idleMinutes 3 (< 5)"),
        ({"idleMinutes": 17}, "idleMinutes 17 (no múltiplo de 5)"),
        ({"idleMinutes": 65}, "idleMinutes 65 (> 60)"),
        ({"idleMinutes": "30"}, "idleMinutes como texto"),
        ({"idleMinutes": 30.0}, "idleMinutes con decimales"),
        ({"idleMinutes": True}, "idleMinutes booleano"),
        ({"version": ""}, "version vacía"),
        ({"version": "   "}, "version solo espacios"),
        ({"version": 26.3}, "version numérica"),
        ({"version": "x" * 40}, "version demasiado larga"),
        ({"worldId": "abc"}, "worldId con formato inválido"),
        ({"worldId": 123}, "worldId numérico"),
        ({"templateId": "abc"}, "templateId con formato inválido"),
        ({"templateId": 7}, "templateId numérico"),
    ]:
        check(start("u1", **kwargs)["statusCode"] == 400, f"{why} -> 400")
    r = start("u1", plan="gigante", idleMinutes=17)
    check(len(body(r)["errors"]) == 2, "varios errores se reportan juntos")

    r = start("u1", plan="basico")
    check(r["statusCode"] == 402 and body(r)["required"] == 2.5, "saldo $2.49 < 1 hora del Básico ($2.50) -> 402")
    check("para 1 hora del plan Básico" in body(r)["error"], "mensaje en singular: '1 hora'")
    encender.MIN_HOURS_TO_START = 2
    r = start("u1", plan="basico")
    check(r["statusCode"] == 402 and body(r)["required"] == 5.0 and "para 2 horas del plan Básico" in body(r)["error"],
          "con MIN_HOURS_TO_START = 2: pide $5.00 y el mensaje dice '2 horas'")
    encender.MIN_HOURS_TO_START = 1
    set_balance("u1", 400)
    r = start("u1", plan="medio")
    check(r["statusCode"] == 402 and body(r)["required"] == 5.0, "saldo $4 < 1 hora del Medio ($5) -> 402")
    r = start("u1", plan="alto")
    check(r["statusCode"] == 402 and body(r)["required"] == 7.5, "saldo $4 < 1 hora del Alto ($7.50) -> 402")
    check(srv("u1") is None, "si no alcanza el saldo, no se crea nada")
    set_balance("u1", 10000)
    world_u2 = world_of("u2")
    r = start("u1", worldId=world_u2)
    check(r["statusCode"] == 404 and srv("u1") is None, "worldId de OTRO usuario -> 404, no se lanza nada")
    r = start("u1", worldId="01ZZZZZZZZZZZZZZZZZZZZZZZZ")
    check(r["statusCode"] == 404, "worldId con formato válido pero inexistente -> 404")
    r = start("u1", templateId=template_of("u2"))
    check(r["statusCode"] == 404 and "Plantilla" in body(r)["error"] and srv("u1") is None,
          "templateId de OTRO usuario -> 404, no se lanza nada")
    r = start("u1", version="1.99.9")
    check(r["statusCode"] == 400 and "usa Minecraft 1.20.1" in body(r)["error"],
          "encender con otra versión que la del mundo -> 400 con mensaje")
    check(srv("u1") is None, "con versión distinta no se lanza nada")
    try:
        wapi.create_world("u1", {"name": "Malo", "version": "1.99.9"}); check(False, "crear mundo con versión inexistente")
    except wapi.ApiError as err:
        check(err.status == 400 and "no existe" in err.message, "crear mundo con versión inexistente -> 400")
    try:
        wapi.create_world("u1", {"name": "Malo", "version": "25w01a"}); check(False, "crear mundo con snapshot")
    except wapi.ApiError as err:
        check(err.status == 400, "crear mundo con snapshot -> 400")
    nw = wapi.create_world("u99", {"name": "Nuevo"})
    check(nw["gameVersion"] == "1.21.4", "mundo vanilla sin versión: queda fija la más reciente de hoy")
    def worlds_of(uid):
        return mc.list_worlds(uid)
    def world_item(uid):
        return worlds_of(uid)[0]
    mojang["down"] = True
    saved = mv._cache["data"]; mv._cache["data"] = None
    r = start("u1")
    check(r["statusCode"] == 503, "si Mojang no responde y no hay caché -> 503")
    mojang["down"] = False; mv._cache["data"] = saved

    # ---------------- encender: éxito ----------------
    set_balance("u1", 10000)  # $100
    r = start("u1", version="1.20.1")
    check(r["statusCode"] == 202 and body(r)["status"] == "STARTING" and body(r)["version"] == "1.20.1",
          "encender con saldo suficiente y versión 1.20.1 -> 202")
    check(len(worlds_of("u1")) == 1 and world_item("u1")["name"]["S"] == "Mi mundo",
          "se abre el mundo indicado (no se crean mundos al encender)")
    check(world_item("u1")["worldVersion"]["S"] == "1.20.1", "la versión se guarda en el MUNDO")
    world1 = world_item("u1")["sk"]["S"].removeprefix("WORLD#")
    check(srv("u1")["worldId"]["S"] == world1, "el servidor recuerda qué mundo abrió")
    check(srv("u1")["templateName"]["S"] == "Normal" and body(estado.main(user_event("u1"), None))["templateName"] == "Normal",
          "el servidor recuerda qué plantilla usó (y GET /servidor la muestra)")
    item = srv("u1")
    iid = item["instanceId"]["S"]
    check(item["status"]["S"] == "STARTING" and item["runningShard"]["S"] == "RUNNING"
          and item["rateCentsPerHour"]["N"] == "250", "servidor STARTING en el índice de encendidos, tarifa $2.50")
    inst = ec2c.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]
    tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
    check(inst["InstanceType"] == "m7g.medium" and tags.get("spawncloud:managed") == "true"
          and tags.get("spawncloud:userId") == "u1", "EC2 lanzada como m7g.medium con etiquetas")
    check(sc.user_for_instance(iid) == "u1", "puente INSTANCE# -> usuario guardado")
    check(not cw.describe_alarms(AlarmNames=[sc.alarm_name(iid)])["MetricAlarms"],
          "ya no se crea alarma: la inactividad la vigila el taxímetro (el arranque cuenta)")
    check(encender.IDLE_OPTIONS == list(range(5, 61, 5)), "apagado por inactividad desde 5 minutos")
    server_id = item["serverId"]["S"]

    r = start("u1")
    check(r["statusCode"] == 409, "encender dos veces -> 409 (un servidor por usuario)")

    # ---------------- evento running ----------------
    t0 = int(time.time()) - 600  # arrancó hace 10 minutos
    eventos.main(ec2_event(iid, "running", t0), None)
    item = srv("u1")
    check(item["status"]["S"] == "RUNNING" and int(item["startedAt"]["N"]) == t0, "evento running -> RUNNING y startedAt")
    eventos.main(ec2_event(iid, "running", t0 + 50), None)
    check(int(srv("u1")["startedAt"]["N"]) == t0, "evento running repetido no mueve startedAt")
    check(eventos.main(ec2_event("i-ajena123", "running"), None).get("ignored"), "instancia ajena se ignora")

    # ---------------- taxímetro: cobro sin dobles ----------------
    now = int(time.time())
    expected = 250 * (now - t0) // 3600  # ~41 centavos por 10 min
    res = taximetro.main({}, None)
    check(res["running"] == 1 and abs(res["chargedCents"] - expected) <= 1, f"taxímetro cobra 10 min del Básico (~{expected} ¢)")
    bal_after = sc.get_balance("u1")
    check(sc.bill_server("u1", int(srv("u1")["lastBilledAt"]["N"]))["charged"] == 0,
          "volver a cobrar hasta el mismo instante -> 0 (idempotente)")
    check(sc.get_balance("u1") == bal_after, "saldo no cambia al repetir")

    # carrera: otra ejecución cobra justo entre la lectura y la escritura
    real_tx = sc.dynamodb.transact_write_items
    state = {"raced": False}
    def racing_tx(**kw):
        if not state["raced"]:
            state["raced"] = True
            sc.dynamodb.transact_write_items = real_tx
            sc.bill_server("u1", now + 60)        # el "otro" taxímetro gana
            sc.dynamodb.transact_write_items = racing_tx
        return real_tx(**kw)
    sc.dynamodb.transact_write_items = racing_tx
    before = sc.get_balance("u1")
    out = sc.bill_server("u1", now + 60)
    sc.dynamodb.transact_write_items = real_tx
    one_minute = 250 * (now + 60 - t0) // 3600 - 250 * (now - t0) // 3600
    check(out["charged"] == 0 and before - sc.get_balance("u1") == one_minute,
          "dos taxímetros a la vez: el minuto se cobra UNA vez (bloqueo optimista)")

    # sin redondeo acumulado: 60 cobros de 1 minuto = 1 hora exacta
    set_srv("u1", startedAt=1_000_000, readyAt=1_000_000, chargedCents=0)
    set_balance("u1", 10000)
    for m in range(1, 61):
        sc.bill_server("u1", 1_000_000 + m * 60)
    check(10000 - sc.get_balance("u1") == 250, "60 cobros de un minuto = $2.50 exactos (sin errores de redondeo)")

    # ---------------- estado ----------------
    set_srv("u1", startedAt=int(time.time()) - 600, chargedCents=0, publicIp="3.3.3.3", readyAt=int(time.time()) - 300)
    b = body(estado.main(user_event("u1"), None))
    check(b["status"] == "RUNNING" and b["address"] == "3.3.3.3:25565" and b["pricePerHour"] == 2.5
          and set(b["plans"]) == {"basico", "medio", "alto"}, "GET /servidor: estado, dirección y planes")
    check(b["plans"]["medio"]["pricePerHour"] == 5.0 and b["plans"]["alto"]["pricePerHour"] == 7.5,
          "precios: Medio $5, Alto $7.50")
    check(b["worldSizeWarning"] is False and b["saveRejected"] is False, "mundo vacío: sin advertencia de tamaño")
    wid = mc.txt(srv("u1"), "worldId")
    ddb.update_item(TableName="spawncloud", Key=mc.world_key("u1", wid),
                    UpdateExpression="SET sizeBytes = :s, lastSaveRejectedAt = :t",
                    ExpressionAttributeValues={":s": {"N": str(int(mc.FREE_BYTES * 0.8))},
                                               ":t": {"N": str(int(time.time()))}})
    b = body(estado.main(user_event("u1"), None))
    check(b["worldSizeWarning"] and b["saveRejected"], "jugando: advierte al 75% y avisa si un guardado se rechazó")
    ddb.update_item(TableName="spawncloud", Key=mc.world_key("u1", wid),
                    UpdateExpression="SET sizeBytes = :z REMOVE lastSaveRejectedAt",
                    ExpressionAttributeValues={":z": {"N": "0"}})

    # ---------------- saldo agotado -> apagar ----------------
    set_balance("u1", 10)                         # 10 centavos
    set_srv("u1", startedAt=int(time.time()) - 3600, readyAt=int(time.time()) - 3600, chargedCents=0)  # debe $2.50
    res = taximetro.main({}, None)
    item = srv("u1")
    check(sc.get_balance("u1") == 0, "saldo agotado: queda en $0, nunca negativo")
    check(res["stoppedNoBalance"] == 1 and item["status"]["S"] == "STOPPING"
          and item["stopReason"]["S"] == "saldo agotado", "saldo agotado -> STOPPING (guardar y apagar)")
    check(taximetro.main({}, None)["stoppedNoBalance"] == 0, "no se manda apagar dos veces")

    # ---------------- terminado: cobro final y cierre ----------------
    set_balance("u1", 5000)
    set_srv("u1", startedAt=int(time.time()) - 7200, readyAt=int(time.time()) - 7200, chargedCents=0)
    end_ts = int(time.time()) - 3600               # corrió exactamente 1 hora
    eventos.main(ec2_event(iid, "shutting-down", end_ts), None)
    item = srv("u1")
    check(item["status"]["S"] == "STOPPED" and "runningShard" not in item and "instanceId" not in item,
          "fin de instancia -> STOPPED y fuera del índice")
    check(5000 - sc.get_balance("u1") == 250 and item["lastSessionCents"]["N"] == "250",
          "cobro final exacto hasta la hora del evento (1 h = $2.50)")
    check(not cw.describe_alarms(AlarmNames=[sc.alarm_name(iid)])["MetricAlarms"], "alarma borrada al apagar")
    check(sc.user_for_instance(iid) is None, "puente INSTANCE# borrado")
    check(eventos.main(ec2_event(iid, "terminated"), None).get("ignored") is not None,
          "evento terminated después de shutting-down se ignora sin fallar")
    check(taximetro.main({}, None) == {"running": 0, "sweptStopped": 0}, "taxímetro sin servidores encendidos: solo barrido y termina")

    # ---------------- apagar por el usuario ----------------
    check(apagar.main(user_event("u1"), None)["statusCode"] == 409, "apagar un servidor apagado -> 409")
    set_balance("u1", 10000)
    b = body(estado.main(user_event("u1"), None))
    check(b["versions"][0] == "1.21.4", "GET /servidor apagado: lista de versiones")
    r = start("u1", plan="medio", idleMinutes=15)
    check(r["statusCode"] == 202 and body(r)["worldId"] == world1 and body(r)["version"] == "1.20.1",
          "\"Más reciente\" en un mundo con versión fija: se abre con la suya (1.20.1), el mismo mundo")
    check(world_item("u1")["worldVersion"]["S"] == "1.20.1", "la versión del mundo no cambia sola")
    iid2 = srv("u1")["instanceId"]["S"]
    check(iid2 != iid, "nueva instancia en cada sesión")
    eventos.main(ec2_event(iid2, "running"), None)
    r = apagar.main(user_event("u1"), None)
    check(r["statusCode"] == 202 and srv("u1")["status"]["S"] == "STOPPING", "apagar -> STOPPING")
    check(apagar.main(user_event("u1"), None)["statusCode"] == 409, "apagar dos veces -> 409")

    # apagado atorado > 10 min -> terminar a la fuerza
    set_srv("u1", stopRequestedAt=int(time.time()) - 700)
    res = taximetro.main({}, None)
    st = ec2c.describe_instances(InstanceIds=[iid2])["Reservations"][0]["Instances"][0]["State"]["Name"]
    check(res["forcedTerminate"] == 1 and st in ("shutting-down", "terminated"), "apagado atorado > 10 min -> se termina a la fuerza")
    eventos.main(ec2_event(iid2, "terminated"), None)

    # ---------------- inactividad (la vigila el taxímetro; el arranque cuenta) ----------------
    def players(iid, value):
        cw.put_metric_data(Namespace="SpawnCloud", MetricData=[{
            "MetricName": "PlayerCount", "Dimensions": [{"Name": "InstanceId", "Value": iid}],
            "Value": value, "Unit": "Count"}])
        # Minecraft sigue respondiendo: así el latido (ServerAlive) no lo apaga antes
        cw.put_metric_data(Namespace="SpawnCloud", MetricData=[{
            "MetricName": "ServerAlive", "Dimensions": [{"Name": "InstanceId", "Value": iid}],
            "Value": 1, "Unit": "Count"}])

    tnow = int(time.time())
    set_balance("u2", 10000)
    start("u2", plan="alto", idleMinutes=60)
    iid3 = srv("u2")["instanceId"]["S"]
    eventos.main(ec2_event(iid3, "running", tnow - 30 * 60), None)
    set_srv("u2", readyAt=tnow - 25 * 60)
    players(iid3, 0)
    taximetro.main({}, None)
    check(srv("u2")["status"]["S"] == "RUNNING", "encendido hace 30 min con 60 min de inactividad -> sigue")
    set_srv("u2", startedAt=tnow - 61 * 60, readyAt=tnow - 55 * 60)
    players(iid3, 0)
    res = taximetro.main({}, None)
    check(res.get("idleStopped") == 1 and srv("u2")["status"]["S"] == "STOPPING"
          and srv("u2")["stopReason"]["S"] == "60 min sin jugadores",
          "60 min desde que encendió sin nadie jugando -> se guarda y apaga")
    check(taximetro.main({}, None).get("idleStopped") is None, "ya apagándose: no repite la orden")

    set_balance("u2b", 10000)
    start("u2b", idleMinutes=10)
    iid3b = srv("u2b")["instanceId"]["S"]
    eventos.main(ec2_event(iid3b, "running", tnow - 20 * 60), None)
    set_srv("u2b", readyAt=tnow - 15 * 60)
    players(iid3b, 3)
    taximetro.main({}, None)
    check(srv("u2b")["status"]["S"] == "RUNNING", "hay jugadores en la ventana -> sigue encendido")

    set_balance("u2c", 10000)
    start("u2c", idleMinutes=5)
    iid3c = srv("u2c")["instanceId"]["S"]
    eventos.main(ec2_event(iid3c, "running", tnow - 6 * 60), None)   # 6 min arrancando, sin readyAt
    taximetro.main({}, None)
    s3c = srv("u2c")
    check(s3c["status"]["S"] == "STOPPING" and "tiempo de inactividad" in s3c["bootError"]["S"]
          and ec2c.describe_instances(InstanceIds=[iid3c])["Reservations"][0]["Instances"][0]["State"]["Name"]
          in ("shutting-down", "terminated"),
          "arranque más largo que el tiempo de inactividad -> se apaga sin guardar y lo explica")
    eventos.main(ec2_event(iid3c, "terminated"), None)
    check(sc.get_balance("u2c") < 10000,
          "el arranque se cobra aunque Minecraft no haya terminado (evita encender y cancelar gratis)")

    # ---------------- respaldo: se perdió el evento running ----------------
    set_balance("u3", 10000)
    start("u3")
    iid4 = srv("u3")["instanceId"]["S"]
    taximetro.main({}, None)
    check(srv("u3")["status"]["S"] == "RUNNING" and "startedAt" in srv("u3"),
          "si se pierde el evento running, el taxímetro lo detecta y empieza a cobrar")

    # carrera: evento llega antes de que exista el puente INSTANCE#
    ddb.delete_item(TableName="spawncloud", Key=sc.instance_key(iid4))
    try:
        eventos.main(ec2_event(iid4, "running"), None)
        check(False, "debió fallar")
    except RuntimeError:
        check(True, "evento de instancia nuestra sin registrar -> falla para que AWS reintente")

    # ---------------- EC2 no se pudo lanzar ----------------
    from botocore.exceptions import ClientError as _CE
    set_balance("u8", 10000)
    real_run = encender.ec2.run_instances
    for code, expect in [("InsufficientInstanceCapacity", "Por ahora no es posible preparar un servidor con este plan"),
                         ("VcpuLimitExceeded", "No se pudo encender el servidor")]:
        def fail(**kw):
            raise _CE({"Error": {"Code": code, "Message": "detalle interno de AWS"}}, "RunInstances")
        encender.ec2.run_instances = fail
        r = start("u8")
        msg = body(r)["error"]
        check(r["statusCode"] == 503 and msg.startswith(expect) and "AWS" not in msg and code not in msg,
              f"EC2 falla ({code}) -> 503 con mensaje genérico, sin detalles de AWS")
        check(srv("u8")["status"]["S"] == "STOPPED" and "runningShard" not in srv("u8"),
              f"EC2 falla ({code}) -> el servidor regresa a STOPPED y sale del índice")
    encender.ec2.run_instances = real_run

    # ---------------- modo económico (Spot con EC2 Fleet) ----------------
    check(estado.PLANS_PUBLIC["basico"]["economyPricePerHour"] == 1.25
          and estado.PLANS_PUBLIC["alto"]["economyMinBalance"] == 3.75,
          "planes públicos: el modo económico cuesta la mitad")
    r = start("u8", mode="gratis")
    check(r["statusCode"] == 400 and "mode" in body(r)["error"], "mode desconocido -> 400")

    # moto no hereda la AMI en versiones creadas con SourceVersion, así que la flota
    # se simula: revisa la versión temporal (user data y etiquetas) y lanza la instancia
    fleets = []
    real_fleet = encender.ec2.create_fleet
    def spy_fleet(**kw):
        spec = kw["LaunchTemplateConfigs"][0]["LaunchTemplateSpecification"]
        data = ec2c.describe_launch_template_versions(LaunchTemplateId=spec["LaunchTemplateId"],
            Versions=[spec["Version"]])["LaunchTemplateVersions"][0]["LaunchTemplateData"]
        fleets.append({**kw, "_data": data})
        tags = data["TagSpecifications"][0]["Tags"]
        iid = ec2c.run_instances(ImageId=ami, MinCount=1, MaxCount=1,
                                 TagSpecifications=[{"ResourceType": "instance", "Tags": tags}]
                                 )["Instances"][0]["InstanceId"]
        return {"Instances": [{"InstanceIds": [iid]}], "Errors": []}
    encender.ec2.create_fleet = spy_fleet
    set_balance("u20", 100)   # 1 h económica del Básico: $1.25 -> no alcanza con $1.00
    r = start("u20", mode="economico")
    check(r["statusCode"] == 402 and "económico" in body(r)["error"], "modo económico: saldo mínimo a su precio")
    set_balance("u20", 125)
    r = start("u20", mode="economico")
    check(r["statusCode"] == 202 and body(r)["mode"] == "economico", "modo económico con saldo justo -> 202")
    f = fleets[-1]
    types = {o["InstanceType"] for o in f["LaunchTemplateConfigs"][0]["Overrides"]}
    check(f["Type"] == "instant" and f["TargetCapacitySpecification"]["DefaultTargetCapacityType"] == "spot"
          and f["SpotOptions"]["AllocationStrategy"] == "price-capacity-optimized"
          and types == set(sc.PLANS["basico"]["spotTypes"]),
          "modo económico: flota instant solo Spot, price-capacity-optimized, entre tipos equivalentes")
    ud20 = gzip.decompress(base64.b64decode(f["_data"]["UserData"])).decode()
    check(f["_data"].get("DisableApiStop") is False,
          "la versión temporal quita DisableApiStop (AWS no lo acepta en Spot)")
    check('MARKET="spot"' in ud20 and any(t["Key"] == "spawncloud:managed" for t in
          f["_data"]["TagSpecifications"][1]["Tags"]),
          "la versión temporal lleva el user data Spot y etiqueta instancia y disco")
    s20 = srv("u20")
    check(s20["mode"]["S"] == "economico" and s20["rateCentsPerHour"]["N"] == "125" and "instanceId" in s20,
          "el servidor guarda el modo y cobra la tarifa económica")
    versions = ec2c.describe_launch_template_versions(LaunchTemplateId=lt)["LaunchTemplateVersions"]
    check(len(versions) == 1, "la versión temporal de la plantilla (user data de la sesión) se borra al lanzar")
    iid20 = s20["instanceId"]["S"]
    eventos.main(ec2_event(iid20, "running"), None)
    b = body(estado.main(user_event("u20"), None))
    check(b["mode"] == "economico" and b["pricePerHour"] == 1.25, "GET /servidor: modo y precio económico")

    # AWS reclama la máquina: aviso de 2 minutos
    warn_t = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    eventos.main({"detail-type": "EC2 Spot Instance Interruption Warning", "time": warn_t,
                  "detail": {"instance-id": iid20, "instance-action": "terminate"}}, None)
    s20 = srv("u20")
    check(s20["status"]["S"] == "STOPPING" and "interruptedAt" in s20 and "capacidad ociosa" in s20["stopReason"]["S"]
          and "AWS" not in s20["stopReason"]["S"],
          "aviso de interrupción Spot -> STOPPING y queda anotado")
    check(body(estado.main(user_event("u20"), None))["interrupted"] is True,
          "mientras guarda, la página sabe que fue AWS")
    check(eventos.main({"detail-type": "EC2 Spot Instance Interruption Warning", "time": warn_t,
                        "detail": {"instance-id": "i-ajena"}}, None).get("ignored"),
          "aviso Spot de una instancia ajena -> se ignora")
    eventos.main(ec2_event(iid20, "terminated"), None)
    b = body(estado.main(user_event("u20"), None))
    check(b["status"] == "STOPPED" and b["interrupted"] is True,
          "apagado por AWS -> la página lo explica al volver a STOPPED")
    set_balance("u20", 10000)
    start("u20")
    check("interruptedAt" not in srv("u20") and srv("u20")["mode"]["S"] == "estable"
          and srv("u20")["rateCentsPerHour"]["N"] == "250",
          "encender de nuevo (estable por defecto) borra el aviso y cobra la tarifa normal")
    eventos.main(ec2_event(srv("u20")["instanceId"]["S"], "terminated"), None)

    # Sin capacidad Spot: NO se cae a bajo demanda
    ran = []
    def spy_run(**kw):
        ran.append(kw)
        return real_run(**kw)
    encender.ec2.run_instances = spy_run
    encender.ec2.create_fleet = lambda **kw: {"Instances": [], "Errors": [{
        "ErrorCode": "InsufficientInstanceCapacity", "ErrorMessage": "detalle interno"}]}
    r = start("u20", mode="economico")
    msg = body(r)["error"]
    check(r["statusCode"] == 503 and body(r)["code"] == "NO_SPOT_CAPACITY"
          and "no hay capacidad para el modo económico" in msg and "Insufficient" not in msg,
          "sin capacidad Spot -> 503: por ahora no hay capacidad para el modo económico")
    check(not ran and srv("u20")["status"]["S"] == "STOPPED" and "runningShard" not in srv("u20"),
          "sin capacidad Spot -> no lanza bajo demanda y regresa a STOPPED")
    check(len(ec2c.describe_launch_template_versions(LaunchTemplateId=lt)["LaunchTemplateVersions"]) == 1,
          "sin capacidad Spot -> la versión temporal de la plantilla también se borra")
    # Fleet rechaza por configuración (no por capacidad): no se le dice al usuario "no hay capacidad"
    encender.ec2.create_fleet = lambda **kw: {"Instances": [], "Errors": [{
        "ErrorCode": "InvalidParameterCombination", "ErrorMessage": "detalle interno"}]}
    r = start("u20", mode="economico")
    check(r["statusCode"] == 503 and "code" not in body(r) and "capacidad" not in body(r)["error"]
          and "detalle" not in body(r)["error"] and srv("u20")["status"]["S"] == "STOPPED",
          "error de configuración de Spot -> 503 genérico (no 'sin capacidad') y regresa a STOPPED")
    encender.ec2.create_fleet = real_fleet
    encender.ec2.run_instances = real_run

    # Partida anterior sin guardado final: no se enciende hasta recuperar o descartar
    w20 = srv("u20")["worldId"]["S"]
    wkey = {"pk": {"S": "USER#u20"}, "sk": {"S": f"WORLD#{w20}"}}
    ddb.update_item(TableName="spawncloud", Key=wkey, UpdateExpression="SET liveSizeBytes = :s",
                    ExpressionAttributeValues={":s": {"N": "100"}})
    r = start("u20")
    check(r["statusCode"] == 409 and body(r)["code"] == "PENDING_RECOVERY" and srv("u20")["status"]["S"] == "STOPPED",
          "partida anterior sin guardado final -> pide recuperar o descartar antes de encender")
    ddb.update_item(TableName="spawncloud", Key=wkey, UpdateExpression="REMOVE liveSizeBytes")

    spot_script = encender._user_data("01SERVERIDXXXXXXXXXXXXXXXX", sc.PLANS["basico"], "1.20.1", "",
                                      msettings.render({}, 0), mode="economico")
    check('MARKET="spot"' in spot_script and 'MARKET="on-demand"' in script
          and "spot/instance-action" in spot_script and "spawncloud-spot-watch.service" in spot_script,
          "bootstrap: en modo económico vigila el aviso de interrupción y guarda el mundo")

    # ---------------- arranque real de Minecraft y latido ----------------
    import time as _t

    def alive(iid, name="ServerAlive", value=1):
        cw.put_metric_data(Namespace="SpawnCloud", MetricData=[{
            "MetricName": name, "Dimensions": [{"Name": "InstanceId", "Value": iid}], "Value": value, "Unit": "Count"}])

    def ec2_state(iid):
        return ec2c.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]

    now10 = int(_t.time())
    # La EC2 ya corre pero Minecraft/Forge todavía arranca
    set_balance("u12", 100000)
    start("u12")
    iid12 = srv("u12")["instanceId"]["S"]
    eventos.main(ec2_event(iid12, "running", now10 - 5 * 60), None)
    set_srv("u12", publicIp="3.3.3.12")
    b = body(estado.main(user_event("u12"), None))
    check(b["status"] == "BOOTING" and b["address"] is None,
          "EC2 encendida pero Minecraft sin responder -> la página ve BOOTING y aún no la dirección")
    res = taximetro.main({}, None)
    check(srv("u12")["status"]["S"] == "RUNNING" and "readyAt" not in srv("u12") and not res.get("bootFailed"),
          "arrancando hace 5 min sin señales -> se le da tiempo (no se cancela)")
    check(int(srv("u12")["chargedCents"]["N"]) > 0,
          "mientras Minecraft arranca la EC2 ya corre y se cobra (no hay arranques gratis)")
    alive(iid12)
    res = taximetro.main({}, None)
    check(res.get("ready") == 1 and "readyAt" in srv("u12"), "llega ServerAlive -> el taxímetro lo marca listo")
    b = body(estado.main(user_event("u12"), None))
    check(b["status"] == "RUNNING" and b["address"] == "3.3.3.12:25565", "ya listo -> RUNNING y con dirección")

    # La página no espera al taxímetro: GET /servidor revisa ServerAlive mientras arranca
    set_balance("u17", 100000)
    start("u17")
    iid17 = srv("u17")["instanceId"]["S"]
    eventos.main(ec2_event(iid17, "running", now10 - 3 * 60), None)
    alive(iid17)
    check(body(estado.main(user_event("u17"), None))["status"] == "RUNNING" and "readyAt" in srv("u17"),
          "GET /servidor ve ServerAlive y lo marca listo al momento")

    # Forge truena por dependencias faltantes -> BootFailed=1
    set_balance("u14", 100000)
    start("u14")
    iid14 = srv("u14")["instanceId"]["S"]
    eventos.main(ec2_event(iid14, "running", now10 - 4 * 60), None)
    alive(iid14, "BootFailed", 1)
    res = taximetro.main({}, None)
    s14 = srv("u14")
    check(res.get("bootFailed") == 1 and s14["status"]["S"] == "STOPPING"
          and "dependencias" in s14["bootError"]["S"] and ec2_state(iid14) in ("shutting-down", "terminated"),
          "BootFailed (faltan dependencias) -> se cancela sin guardar y se guarda el motivo")
    eventos.main(ec2_event(iid14, "terminated"), None)
    b = body(estado.main(user_event("u14"), None))
    check(b["status"] == "STOPPED" and "dependencias" in b["bootError"], "la página explica por qué no arrancó")
    check(sc.BOOT_FAIL_REASONS[2].startswith("Hay mods incompatibles") and "memoria" in sc.BOOT_FAIL_REASONS[3],
          "motivos de falla: incompatibles y sin memoria")

    # Nunca respondió en 25 min -> se cancela
    set_balance("u15", 100000)
    start("u15")
    iid15 = srv("u15")["instanceId"]["S"]
    eventos.main(ec2_event(iid15, "running", now10 - 26 * 60), None)
    taximetro.main({}, None)
    check(srv("u15")["status"]["S"] == "STOPPING" and "a tiempo" in srv("u15")["bootError"]["S"],
          "arrancando hace 26 min sin responder -> se cancela por tiempo")
    eventos.main(ec2_event(iid15, "terminated"), None)
    set_balance("u15", 100000)
    start("u15")
    check("bootError" not in srv("u15") and "readyAt" not in srv("u15"), "al volver a encender se limpia el motivo anterior")

    # Cancelar mientras arranca: se termina sin guardar (no manda SSM)
    set_balance("u16", 100000)
    start("u16")
    iid16 = srv("u16")["instanceId"]["S"]
    eventos.main(ec2_event(iid16, "running"), None)
    sent = []
    real_send = sc.ssm.send_command
    sc.ssm.send_command = lambda **kw: sent.append(kw)
    r = apagar.main(user_event("u16"), None)
    sc.ssm.send_command = real_send
    check(r["statusCode"] == 202 and not sent and ec2_state(iid16) in ("shutting-down", "terminated")
          and "cancelado" in srv("u16")["stopReason"]["S"], "cancelar durante el arranque -> termina sin guardar")

    # Latido: ya listo pero dejó de mandar ServerAlive (colgado o se cayó un mod)
    set_balance("u10", 100000)
    start("u10", idleMinutes=60)
    iid10 = srv("u10")["instanceId"]["S"]
    eventos.main(ec2_event(iid10, "running", now10 - 40 * 60), None)
    set_srv("u10", readyAt=now10 - 30 * 60)
    res = taximetro.main({"checkHeartbeat": True}, None)
    check(res["silentStopped"] >= 1 and srv("u10")["status"]["S"] == "STOPPING"
          and srv("u10")["stopReason"]["S"] == "el servidor dejó de responder",
          "listo hace 30 min y sin ServerAlive -> se guarda y apaga (no sigue cobrando)")

    set_balance("u11", 100000)
    start("u11", idleMinutes=60)
    iid11 = srv("u11")["instanceId"]["S"]
    eventos.main(ec2_event(iid11, "running", now10 - 40 * 60), None)
    set_srv("u11", readyAt=now10 - 30 * 60)
    alive(iid11)
    res = taximetro.main({"checkHeartbeat": True}, None)
    check(res["silentStopped"] == 0 and srv("u11")["status"]["S"] == "RUNNING",
          "mandó ServerAlive hace poco -> sigue encendido")

    # ---------------- IP faltante ----------------
    set_balance("u13", 100000)
    start("u13")
    iid13 = srv("u13")["instanceId"]["S"]
    eventos.main(ec2_event(iid13, "running"), None)     # en moto la instancia no tiene IP pública
    set_srv("u13", readyAt=int(time.time()))           # Minecraft ya responde
    ddb.update_item(TableName="spawncloud", Key=sc.server_key("u13"), UpdateExpression="REMOVE publicIp")
    check(body(estado.main(user_event("u13"), None))["address"] is None, "sin IP -> la página no puede mostrar dirección")
    real_ip = "203.0.113.7"
    real_describe = sc.ec2.describe_instances
    def describe_with_ip(**kw):
        res = real_describe(**kw)
        for r in res["Reservations"]:
            for i in r["Instances"]:
                if i["InstanceId"] == iid13:
                    i["PublicIpAddress"] = real_ip
        return res
    sc.ec2.describe_instances = describe_with_ip
    res = taximetro.main({}, None)
    check(res.get("ipRecovered") == 1 and srv("u13")["publicIp"]["S"] == real_ip
          and body(estado.main(user_event("u13"), None))["address"] == f"{real_ip}:25565",
          "taxímetro: RUNNING sin IP -> la vuelve a leer y la página ya muestra la dirección")
    check(taximetro.main({}, None).get("ipRecovered") is None, "con IP ya guardada no vuelve a escribirla")
    sc.ec2.describe_instances = real_describe

    # ---------------- versión fija por mundo ----------------
    set_balance("u9", 10000)
    r = start("u9", version="1.20.1")
    check(r["statusCode"] == 400 and "usa Minecraft 1.21.4" in body(r)["error"] and srv("u9") is None,
          "un mundo creado con la más reciente no se abre con otra versión")
    r = start("u9")
    check(r["statusCode"] == 202 and body(r)["version"] == "1.21.4", "\"Más reciente\" abre el mundo con su versión")
    set_srv("u9", status="STOPPED")
    # Mundo de antes de este cambio (sin versión fija): la fija su primer arranque
    old_world = wapi.create_world("u9", {"name": "Viejo"})["worldId"]
    ddb.update_item(TableName="spawncloud", Key=wapi.world_key("u9", old_world), UpdateExpression="REMOVE gameVersion")
    r = start("u9", worldId=old_world, version="1.12.2")
    check(r["statusCode"] == 202 and body(r)["version"] == "1.12.2", "mundo viejo sin versión: abre con la elegida")
    check(mc.get_world("u9", old_world)["gameVersion"]["S"] == "1.12.2", "...y desde ahí queda fija")
    set_srv("u9", status="STOPPED")
    check(start("u9", worldId=old_world, version="1.20.1")["statusCode"] == 400, "...otra versión ya no se permite")

    # ---------------- cancelar el arranque mientras se lanza la EC2 ----------------
    def ec2_state(i):
        return ec2c.describe_instances(InstanceIds=[i])["Reservations"][0]["Instances"][0]["State"]["Name"]
    set_balance("u21", 10000)
    real_launch = encender._launch_on_demand
    def launch_and_cancel(*a, **k):
        iid_ = real_launch(*a, **k)
        r_ = apagar.main(user_event("u21"), None)   # el usuario cancela antes de que se guarde el instanceId
        check(r_["statusCode"] == 202, "cancelar mientras se lanza la EC2 -> 202 (no 500)")
        return iid_
    encender._launch_on_demand = launch_and_cancel
    start("u21")
    encender._launch_on_demand = real_launch
    iid21 = srv("u21")["instanceId"]["S"]
    check(srv("u21")["status"]["S"] == "STOPPING" and ec2_state(iid21) in ("shutting-down", "terminated"),
          "server_start termina la EC2 que se canceló mientras se lanzaba")

    # Si terminar falla al cancelar, la respuesta no es 500 y el taxímetro la termina en ~1.5 min
    set_balance("u22", 10000)
    start("u22")
    iid22 = srv("u22")["instanceId"]["S"]
    from botocore.exceptions import ClientError
    real_term = sc.force_terminate
    def broken(_):
        raise ClientError({"Error": {"Code": "RequestLimitExceeded", "Message": "x"}}, "TerminateInstances")
    sc.force_terminate = broken
    check(apagar.main(user_event("u22"), None)["statusCode"] == 202, "cancelar con fallo al terminar -> 202 igual")
    sc.force_terminate = real_term
    check(ec2_state(iid22) not in ("shutting-down", "terminated"), "(la EC2 sigue viva tras el fallo)")
    set_srv("u22", stopRequestedAt=int(time.time()) - sc.CANCEL_GRACE_SECONDS - 5)
    taximetro.main({}, None)
    check(ec2_state(iid22) in ("shutting-down", "terminated"),
          "arranque cancelado atorado: el taxímetro lo termina a los 90 s, no a los 10 min")

    # ---------------- protección DisableApiStop (también bloquea terminar) ----------------
    set_balance("u24", 10000)
    start("u24"); i24 = srv("u24")["instanceId"]["S"]
    eventos.main(ec2_event(i24, "running"), None)
    protected = {i24}
    real_term_api, real_mod = sc.ec2.terminate_instances, getattr(sc.ec2, "modify_instance_attribute")
    calls24 = []
    def term_api(**kw):
        if set(kw["InstanceIds"]) & protected:
            raise ClientError({"Error": {"Code": "OperationNotPermitted", "Message": "Modify its 'disableApiStop'"}},
                              "TerminateInstances")
        return real_term_api(**kw)
    def mod_api(**kw):
        calls24.append(kw)
        if kw.get("DisableApiStop") == {"Value": False}:
            protected.discard(kw["InstanceId"])
            return {}
        return real_mod(**kw)
    sc.ec2.terminate_instances, sc.ec2.modify_instance_attribute = term_api, mod_api
    r = apagar.main(user_event("u24"), None)
    sc.ec2.terminate_instances, sc.ec2.modify_instance_attribute = real_term_api, real_mod
    check(r["statusCode"] == 202 and calls24 and ec2_state(i24) in ("shutting-down", "terminated"),
          "instancia con DisableApiStop: se quita la protección y se termina (antes quedaba viva)")

    # ---------------- cancelar/apagar en sesiones posteriores (mundo ya guardado) ----------------
    set_balance("u23", 100000)
    w23 = world_of("u23")
    wkey23 = mc.world_key("u23", w23)
    def end_session(uid):
        i = srv(uid)["instanceId"]["S"]
        eventos.main(ec2_event(i, "terminated"), None)
        check(srv(uid)["status"]["S"] == "STOPPED", f"{uid}: la sesión termina en STOPPED")
    # Sesión 1: juega y guarda normal; el mundo queda con su guardado
    start("u23"); i1 = srv("u23")["instanceId"]["S"]
    eventos.main(ec2_event(i1, "running"), None); set_srv("u23", readyAt=int(time.time()))
    sent23 = []; real_send = sc.ssm.send_command; sc.ssm.send_command = lambda **kw: sent23.append(kw)
    check(apagar.main(user_event("u23"), None)["statusCode"] == 202 and sent23, "sesión 1 lista: apagar guarda (SSM)")
    sc.ssm.send_command = real_send
    end_session("u23")
    ddb.update_item(TableName="spawncloud", Key=wkey23, UpdateExpression="SET sizeBytes = :b, lastSavedAt = :t",
                    ExpressionAttributeValues={":b": {"N": "52428800"}, ":t": {"N": "1700000000"}})
    def world23():
        return mc.get_world("u23", w23)
    # Sesión 2: cancelar mientras la EC2 aún no corre (STARTING)
    r = start("u23"); check(r["statusCode"] == 202, "sesión 2: encender un mundo ya guardado -> 202")
    i2 = srv("u23")["instanceId"]["S"]
    r = apagar.main(user_event("u23"), None)
    check(r["statusCode"] == 202 and ec2_state(i2) in ("shutting-down", "terminated"),
          "sesión 2: cancelar en STARTING -> 202 y la EC2 se termina")
    end_session("u23")
    w = world23()
    check(w["sizeBytes"]["N"] == "52428800" and w["lastSavedAt"]["N"] == "1700000000" and "liveSizeBytes" not in w,
          "sesión 2: el mundo guardado queda intacto y sin slot pendiente")
    # Sesión 3: cancelar con la EC2 corriendo pero Minecraft aún arrancando (sin ServerAlive)
    r = start("u23"); check(r["statusCode"] == 202, "sesión 3: se puede volver a encender (sin PENDING_RECOVERY)")
    i3 = srv("u23")["instanceId"]["S"]
    eventos.main(ec2_event(i3, "running"), None)
    r = apagar.main(user_event("u23"), None)
    check(r["statusCode"] == 202 and ec2_state(i3) in ("shutting-down", "terminated"),
          "sesión 3: cancelar mientras Minecraft arranca -> 202, termina sin guardar")
    end_session("u23")
    check(world23()["lastSavedAt"]["N"] == "1700000000", "sesión 3: el mundo guardado sigue intacto")
    # Sesión 4: Minecraft ya respondió (ServerAlive) pero el taxímetro aún no lo anota: apagar GUARDA
    start("u23"); i4 = srv("u23")["instanceId"]["S"]
    eventos.main(ec2_event(i4, "running", int(time.time()) - 120), None)
    alive(i4)
    sent23.clear(); sc.ssm.send_command = lambda **kw: sent23.append(kw)
    r = apagar.main(user_event("u23"), None)
    sc.ssm.send_command = real_send
    check(r["statusCode"] == 202 and sent23 and "readyAt" in srv("u23") and ec2_state(i4) == "running",
          "sesión 4: Minecraft recién listo -> apagar guarda el mundo en vez de cancelar")
    end_session("u23")
    # Sesión 5: el usuario cancela mientras se lanza la EC2
    real_launch = encender._launch_on_demand
    def launch_and_cancel23(*a, **k):
        i_ = real_launch(*a, **k)
        check(apagar.main(user_event("u23"), None)["statusCode"] == 202, "sesión 5: cancelar durante el lanzamiento -> 202")
        return i_
    encender._launch_on_demand = launch_and_cancel23
    start("u23"); encender._launch_on_demand = real_launch
    i5 = srv("u23")["instanceId"]["S"]
    check(ec2_state(i5) in ("shutting-down", "terminated"), "sesión 5: la EC2 lanzada se termina")
    end_session("u23")
    check(start("u23")["statusCode"] == 202, "sesión 6: después de todo, el mundo se sigue pudiendo encender")

    # ---------------- nunca dejar instancias DETENIDAS ----------------
    def inst_state(i):
        return ec2c.describe_instances(InstanceIds=[i])["Reservations"][0]["Instances"][0]["State"]["Name"]

    set_balance("u4", 10000)
    start("u4")
    iid5 = srv("u4")["instanceId"]["S"]
    t5 = int(time.time()) - 600
    eventos.main(ec2_event(iid5, "running", t5), None)
    set_srv("u4", readyAt=t5)                      # Minecraft listo desde el arranque
    ec2c.stop_instances(InstanceIds=[iid5])        # p. ej. mantenimiento de AWS
    eventos.main(ec2_event(iid5, "stopped", t5 + 360), None)
    check(inst_state(iid5) in ("shutting-down", "terminated"), "evento stopped -> la instancia se TERMINA")
    check(srv("u4")["status"]["S"] == "STOPPED" and int(srv("u4")["lastSessionCents"]["N"]) == 25,
          "evento stopped -> cobro final (6 min = $0.25) y servidor STOPPED")
    eventos.main(ec2_event(iid5, "terminated"), None)
    check(srv("u4")["status"]["S"] == "STOPPED", "terminated posterior no rompe nada")

    # barrido del taxímetro: instancia nuestra detenida sin evento
    lost = ec2c.run_instances(ImageId=ami, MinCount=1, MaxCount=1, TagSpecifications=[{
        "ResourceType": "instance", "Tags": [{"Key": "spawncloud:managed", "Value": "true"}]}])["Instances"][0]["InstanceId"]
    other = ec2c.run_instances(ImageId=ami, MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    ec2c.stop_instances(InstanceIds=[lost, other])
    res = taximetro.main({}, None)
    check(res["sweptStopped"] == 1 and inst_state(lost) in ("shutting-down", "terminated"),
          "barrido: instancia de Spawn Cloud detenida -> se termina")
    check(inst_state(other) == "stopped", "barrido: instancias ajenas detenidas NO se tocan")
    check(taximetro.main({}, None)["sweptStopped"] == 0, "barrido sin detenidas -> no hace nada")

    # ---------------- mundos con Forge ----------------
    import modding
    modding._get = lambda url: {"promos": {"1.20.1-recommended": "47.3.0", "1.20.1-latest": "47.4.1",
                                           "1.21.4-latest": "54.1.0", "1.16.5-recommended": "36.2.34"}}
    boto3.client("s3").create_bucket(Bucket="mundos-test")
    set_balance("u20", 10000)
    fw = wapi.create_world("u20", {"name": "Modded", "loader": "forge", "version": "1.20.1"})
    check(fw["forgeVersion"] == "47.3.0", "mundo Forge: se fija la versión recomendada de Forge")
    mod = {"projectId": "AANobbMI", "slug": "sodium", "title": "Mod X", "fileName": "modx-1.0.jar",
           "url": "https://cdn.modrinth.com/data/AANobbMI/versions/1/modx-1.0.jar", "sha512": "a" * 128}
    ddb.update_item(TableName="spawncloud", Key=wapi.world_key("u20", fw["worldId"]),
                    UpdateExpression="SET modsJson = :m", ExpressionAttributeValues={":m": {"S": json.dumps([mod])}})
    r = start("u20", worldId=fw["worldId"])
    check(r["statusCode"] == 400 and "Medio o Alto" in body(r)["error"], "Forge con plan Básico -> 400")
    r = start("u20", worldId=fw["worldId"], plan="medio", version="1.21.4")
    check(r["statusCode"] == 400 and "1.20.1" in body(r)["error"], "Forge con otra versión de Minecraft -> 400")
    r = start("u20", worldId=fw["worldId"], plan="medio")
    check(r["statusCode"] == 202 and body(r)["version"] == "1.20.1", "Forge: enciende con su versión fija")
    sent = json.loads(boto3.client("s3").get_object(
        Bucket="mundos-test", Key=f"worlds/u20/{fw['worldId']}/mods.json")["Body"].read())
    check(sent == [{"fileName": mod["fileName"], "url": mod["url"], "sha512": mod["sha512"]}],
          "la lista de mods para la instancia: solo nombre, URL de Modrinth y sha512")
    iid = srv("u20")["instanceId"]["S"]
    ud = boto3.client("ec2").describe_instance_attribute(InstanceId=iid, Attribute="userData")["UserData"]["Value"]
    script = gzip.decompress(base64.b64decode(ud)).decode()
    check('LOADER="forge"' in script and 'FORGE_VERSION="47.3.0"' in script and "mods.json" in script
          and 'WORLD_URL=""' in script, "user data: Forge, su versión y la URL prefirmada de los mods")
    bridge = sc.bridge_for_instance(iid)
    check(bridge["worldId"]["S"] == fw["worldId"], "el puente INSTANCE# guarda el mundo (para los guardados)")
    eventos.main(ec2_event(iid, "terminated"), None)
    check(sc.user_for_instance(iid) is None and "expiresAt" in sc.bridge_for_instance(iid),
          "al terminar, el puente queda cerrado con caducidad (para el guardado final)")

    print(f"\n{passed} pruebas OK")


run()
