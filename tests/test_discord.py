"""Pruebas del bot de Discord: firma, vínculo de cuentas y comandos.

Discord y las Lambdas de la API se simulan: la firma se hace con una llave
Ed25519 de prueba, las llamadas a la API se capturan y las respuestas a Discord
se interceptan antes de salir. DynamoDB con moto.

Cubre: firma Ed25519 (válida, alterada, vieja), PING, autocompletar, respuesta
diferida, códigos de vinculación (vencidos, de un solo uso, reemplazo), cuentas
sin vincular, que cada comando llame a la API con el usuario correcto, y el QR
de CoDi como imagen adjunta.

Uso: python tests/test_discord.py
"""
import base64
import io
import json
import os
import sys
import time

import boto3
from moto import mock_aws
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

KEY = Ed25519PrivateKey.generate()
PUB = KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey", "WORLDS_BUCKET": "mundos-test",
    "DISCORD_PUBLIC_KEY": PUB, "DISCORD_WORKER_FN": "spawncloud-discord-worker",
    "SERVER_STATUS_FN": "status-fn", "SERVER_START_FN": "start-fn", "SERVER_STOP_FN": "stop-fn",
    "RECHARGE_CREATE_FN": "recharge-fn", "SITE_URL": "https://app.test",
})
LAMBDAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")
for _d in ("shared/python", "discord", "worlds", "templates"):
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
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                              {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    import common
    import discord_common as dc
    import discord_interactions as di
    import discord_link_api as dl
    import discord_worker as dw
    import ed25519_verify

    # ---------------- Ed25519 ----------------
    msg = b"hola discord"
    sig = KEY.sign(msg)
    pub = bytes.fromhex(PUB)
    check(ed25519_verify.verify(pub, msg, sig), "Ed25519: firma válida se acepta")
    check(not ed25519_verify.verify(pub, msg + b"!", sig), "Ed25519: mensaje alterado se rechaza")
    check(not ed25519_verify.verify(pub, msg, sig[:63] + bytes([sig[63] ^ 1])), "Ed25519: firma alterada se rechaza")
    other = Ed25519PrivateKey.generate().sign(msg)
    check(not ed25519_verify.verify(pub, msg, other), "Ed25519: firma de otra llave se rechaza")
    # Vector 1 del RFC 8032 (mensaje vacío)
    check(ed25519_verify.verify(
        bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"), b"",
        bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555"
                      "fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")),
        "Ed25519: vector de prueba del RFC 8032")

    # ---------------- endpoint de interacciones ----------------
    invoked = []
    di.lambda_client.invoke = lambda **kw: invoked.append(kw) or {"StatusCode": 202}

    def signed(body: dict, ts=None, key=KEY):
        raw = json.dumps(body)
        ts = str(ts or int(time.time()))
        return {"headers": {"x-signature-ed25519": key.sign(ts.encode() + raw.encode()).hex(),
                            "x-signature-timestamp": ts}, "body": raw}

    def resp(event):
        r = di.main(event, None)
        return r["statusCode"], json.loads(r["body"])

    check(resp(signed({"type": 1}))[1] == {"type": 1}, "PING firmado -> PONG")
    bad = signed({"type": 1})
    bad["body"] = json.dumps({"type": 2})
    check(resp(bad)[0] == 401, "cuerpo distinto al firmado -> 401")
    check(resp(signed({"type": 1}, key=Ed25519PrivateKey.generate()))[0] == 401, "firmado con otra llave -> 401")
    check(resp(signed({"type": 1}, ts=int(time.time()) - 3600))[0] == 401, "firma de hace una hora -> 401 (repetición)")
    check(resp({"headers": {}, "body": "{}"})[0] == 401, "sin headers de firma -> 401")
    b64 = signed({"type": 1})
    b64.update(body=base64.b64encode(b64["body"].encode()).decode(), isBase64Encoded=True)
    check(resp(b64)[1] == {"type": 1}, "cuerpo en base64 (API Gateway) también se verifica")

    def interaction(name, user="d1", options=None, kind=2, in_guild=True):
        u = {"id": user, "username": f"jugador_{user}", "global_name": f"Jugador {user}"}
        it = {"type": kind, "application_id": "APP", "token": "TOKEN", "data": {"name": name, "options": options or []}}
        it.update({"member": {"user": u}} if in_guild else {"user": u})
        return it

    status, body = resp(signed(interaction("estado")))
    check(status == 200 and body == {"type": 5, "data": {"flags": 64}}, "comando -> respuesta diferida solo visible para quien lo usó")
    check(invoked and invoked[-1]["InvocationType"] == "Event"
          and json.loads(invoked[-1]["Payload"])["data"]["name"] == "estado",
          "el comando se pasa al worker en segundo plano")

    # ---------------- vínculo desde la página ----------------
    def web(route, uid="u1"):
        r = dl.main({"routeKey": route, "requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}}}, None)
        return r["statusCode"], json.loads(r["body"])

    check(web("GET /discord") == (200, {"linked": False, "discordName": None}), "página: sin Discord vinculado")
    status, code = web("POST /discord/codigo")
    check(status == 201 and len(code["code"]) == 9 and code["code"][4] == "-"
          and not set(code["code"]) & set("01OIL"), "página: código XXXX-XXXX sin caracteres ambiguos")

    # ---------------- worker: respuestas a Discord ----------------
    sent = []

    class FakeRes(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_urlopen(req, timeout=None):
        sent.append(req)
        return FakeRes(b"{}")
    dw.urllib.request.urlopen = fake_urlopen

    def last_embed():
        req = sent[-1]
        body = req.data
        if req.headers.get("Content-type", "").startswith("multipart"):
            body = body.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0]
        return json.loads(body)["embeds"][0]

    api_calls = []
    canned = {}
    def fake_invoke(FunctionName, Payload):
        ev = json.loads(Payload)
        api_calls.append((FunctionName, ev))
        status, body = canned[FunctionName]
        return {"Payload": io.BytesIO(json.dumps({"statusCode": status, "body": json.dumps(body)}).encode())}
    dw.lambda_client.invoke = fake_invoke

    def cmd(name, user="d1", **opts):
        dw.main(interaction(name, user, [{"name": k, "value": v} for k, v in opts.items()]), None)
        return last_embed()

    e = cmd("estado")
    req = sent[-1]
    check(req.get_method() == "PATCH" and req.full_url.endswith("/webhooks/APP/TOKEN/messages/@original")
          and req.headers["User-agent"].startswith("DiscordBot"),
          "el worker edita el mensaje diferido con el token de la interacción")
    check("vincula" in e["description"].lower() and not api_calls, "sin vincular -> explica cómo vincular y no llama a la API")

    e = cmd("vincular", codigo="ZZZZ-ZZZZ")
    check("no existe" in e["description"], "/vincular con código inexistente -> error claro")
    e = cmd("vincular", codigo="abc")
    check("no es válido" in e["description"], "/vincular con código mal escrito -> error claro")
    e = cmd("vincular", codigo=code["code"].lower().replace("-", " "))
    check(e["title"] == "Cuenta vinculada" and dc.user_for_discord("d1") == "u1",
          "/vincular acepta el código en minúsculas o con espacios y vincula")
    check(web("GET /discord") == (200, {"linked": True, "discordName": "Jugador d1"}), "la página ve el vínculo")
    e = cmd("vincular", user="d2", codigo=code["code"])
    check("no existe" in e["description"] and dc.user_for_discord("d2") is None, "el código sirve una sola vez")

    # Código vencido (el TTL de DynamoDB borra tarde)
    _, old = web("POST /discord/codigo", "u2")
    ddb.update_item(TableName="spawncloud", Key=dc.code_key(dc.normalize_code(old["code"])),
                    UpdateExpression="SET expiresAt = :t", ExpressionAttributeValues={":t": {"N": "1"}})
    e = cmd("vincular", user="d2", codigo=old["code"])
    check("venció" in e["description"] and dc.user_for_discord("d2") is None, "código vencido -> no vincula")

    # Un Discord ya vinculado a otra cuenta no se roba con otro código
    _, c2 = web("POST /discord/codigo", "u2")
    e = cmd("vincular", user="d1", codigo=c2["code"])
    check("otra cuenta" in e["description"] and dc.user_for_discord("d1") == "u1",
          "Discord ya vinculado a otra cuenta -> pide /desvincular")
    # La misma cuenta con un Discord nuevo: reemplaza al anterior
    _, c3 = web("POST /discord/codigo", "u1")
    cmd("vincular", user="d3", codigo=c3["code"])
    check(dc.user_for_discord("d3") == "u1" and dc.user_for_discord("d1") is None,
          "vincular otro Discord a la misma cuenta reemplaza al anterior")

    # ---------------- comandos que llaman a la API ----------------
    ddb.put_item(TableName="spawncloud", Item={"pk": {"S": "USER#u1"}, "sk": {"S": "PROFILE"},
                                            "balanceCents": {"N": "12345"}, "discordId": {"S": "d3"},
                                            "discordName": {"S": "Jugador d3"}})
    e = cmd("saldo", user="d3")
    check("$123.45MXN" in e["description"], "/saldo con el formato de dinero de la página")

    canned["status-fn"] = (200, {"status": "RUNNING", "address": "1.2.3.4:25565", "worldName": "Isla",
                                 "version": "1.21.4", "forgeVersion": None, "sessionCost": 1.5,
                                 "pricePerHour": 1.25, "mode": "economico", "minutesLeft": 90,
                                 "idleMinutes": 30, "balance": 100})
    e = cmd("estado", user="d3")
    fn, ev = api_calls[-1]
    check(fn == "status-fn" and common.get_user_id(ev) == "u1",
          "/estado llama a server-status como el usuario vinculado")
    fields = {f["name"]: f["value"] for f in e["fields"]}
    check("1.2.3.4:25565" in e["description"] and "económico" in fields["Esta sesión"]
          and fields["Saldo alcanza para"] == "~1.5 h", "/estado encendido: dirección, costo, modo y horas")
    canned["status-fn"] = (200, {"status": "STOPPED", "balance": 10, "interrupted": True,
                                 "bootError": None})
    e = cmd("estado", user="d3")
    check("capacidad ociosa" in e["description"] and "AWS" not in e["description"],
          "/estado apagado explica que la capacidad ociosa dejó de estar disponible (sin nombrar a AWS)")

    canned["start-fn"] = (202, {"plan": "medio", "mode": "economico", "version": "1.21.4"})
    e = cmd("encender", user="d3", mundo="01W", plantilla="01T", plan="medio", modo="economico")
    fn, ev = api_calls[-1]
    body = json.loads(ev["body"])
    check(fn == "start-fn" and body == {"plan": "medio", "mode": "economico", "idleMinutes": 30,
                                        "version": "latest", "worldId": "01W", "templateId": "01T"},
          "/encender manda el body de la página con valores por defecto")
    check("económico" in e["description"], "/encender confirma plan y modo")
    canned["start-fn"] = (503, {"error": "Por ahora no hay capacidad para el modo económico."})
    e = cmd("encender", user="d3", mundo="01W", plantilla="01T", modo="economico")
    check(e["title"] == "No se pudo encender" and "capacidad" in e["description"],
          "/encender muestra el error de la API tal cual (sin capacidad Spot)")

    canned["stop-fn"] = (409, {"error": "Tu servidor no está encendido"})
    e = cmd("apagar", user="d3")
    check("no está encendido" in e["description"], "/apagar sin servidor -> mensaje de la API")

    png = b"\x89PNG\r\n\x1a\nQR"
    canned["recharge-fn"] = (201, {"amount": 50, "expiresAt": 1999999999,
                                   "qrImage": "data:image/png;base64," + base64.b64encode(png).decode()})
    e = cmd("recargar", user="d3", monto=50)
    fn, ev = api_calls[-1]
    req = sent[-1]
    check(fn == "recharge-fn" and json.loads(ev["body"]) == {"amount": 50, "method": "qr"},
          "/recargar llama a recharge-create (QR por defecto)")
    check(req.headers["Content-type"].startswith("multipart/form-data") and png in req.data
          and e["image"]["url"] == "attachment://codi.png" and "$50.00MXN" in e["title"],
          "/recargar manda el QR de CoDi como imagen adjunta")
    # Cobro al celular: con el número de la opción, o el que ya tenía guardado
    canned["recharge-fn"] = (201, {"amount": 50, "expiresAt": 1999999999, "method": "phone", "phoneLast4": "5678"})
    e = cmd("recargar", user="d3", monto=50, metodo="phone", celular="5512345678")
    fn, ev = api_calls[-1]
    check(json.loads(ev["body"]) == {"amount": 50, "method": "phone", "phoneNumber": "5512345678"}
          and "5678" in e["description"] and "image" not in e,
          "/recargar metodo:celular manda el cobro al celular (sin QR)")
    n = len(api_calls)
    e = cmd("recargar", user="d3", monto=50, metodo="phone")
    check(len(api_calls) == n and "celular" in e["description"], "sin número guardado ni escrito -> lo pide")
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": "PROFILE"}},
                    UpdateExpression="SET codiPhone = :p", ExpressionAttributeValues={":p": {"S": "5599998888"}})
    cmd("recargar", user="d3", monto=50, metodo="phone")
    check(json.loads(api_calls[-1][1]["body"])["phoneNumber"] == "5599998888", "usa el celular que ya tenía guardado")
    canned["recharge-fn"] = (400, {"error": "El monto debe estar entre $10.00MXN y $1,000.00MXN"})
    e = cmd("recargar", user="d3", monto=5)
    check("entre" in e["description"], "/recargar fuera de rango -> mensaje de la API")

    # La Lambda de la API truena: respuesta genérica, sin detalles
    def boom(FunctionName, Payload):
        return {"FunctionError": "Unhandled", "Payload": io.BytesIO(b'{"errorMessage": "KeyError: secreto"}')}
    dw.lambda_client.invoke = boom
    e = cmd("estado", user="d3")
    check("secreto" not in json.dumps(e) and "Intenta de nuevo" in e["description"],
          "si la API falla, el usuario no ve detalles internos")
    dw.lambda_client.invoke = fake_invoke

    # Discord caído: el worker no truena (no hay reintento que duplique un cobro)
    def down(req, timeout=None):
        raise dw.urllib.error.URLError("sin red")
    dw.urllib.request.urlopen = down
    check(dw.main(interaction("saldo", "d3"), None) == {"ok": False}, "si Discord no responde, el worker termina sin reintentar")
    dw.urllib.request.urlopen = fake_urlopen

    # ---------------- autocompletar ----------------
    import worlds_api as wapi
    import templates_api as tapi
    import minecraft_versions as mv
    mv.get_manifest = lambda: {"latest": {"release": "1.21.4"}, "versions": [
        {"id": "25w01a", "type": "snapshot"}, {"id": "1.21.4", "type": "release"},
        {"id": "1.21.1", "type": "release"}, {"id": "1.20.1", "type": "release"},
        {"id": "1.2.5", "type": "release"}, {"id": "1.2.4", "type": "release"}]}
    wapi.create_world("u1", {"name": "Isla de Angel"})
    wapi.create_world("u1", {"name": "Navidad"})
    tapi.create("u1", {"name": "Difícil", "settings": {}})
    status, body = resp(signed(interaction("encender", "d3", [{"name": "mundo", "value": "nav", "focused": True}], kind=4)))
    choices = body["data"]["choices"]
    check(body["type"] == 8 and [c["name"] for c in choices] == ["Navidad"],
          "autocompletar filtra los mundos del usuario por lo escrito")
    status, body = resp(signed(interaction("encender", "d3", [{"name": "plantilla", "value": "", "focused": True}],
                                           kind=4, in_guild=False)))
    check([c["name"] for c in body["data"]["choices"]] == ["Difícil"], "autocompletar plantillas (también por DM)")
    status, body = resp(signed(interaction("encender", "d3", [{"name": "version", "value": "", "focused": True}], kind=4)))
    check([c["value"] for c in body["data"]["choices"]] == ["latest", "1.21.4", "1.21.1", "1.20.1", "1.2.5"],
          "autocompletar versiones: más reciente y las oficiales con servidor (sin snapshots ni anteriores a 1.2.5)")
    status, body = resp(signed(interaction("encender", "d3", [{"name": "version", "value": "1.21", "focused": True}], kind=4)))
    check([c["value"] for c in body["data"]["choices"]] == ["1.21.4", "1.21.1"], "autocompletar versiones filtra por lo escrito")
    status, body = resp(signed(interaction("encender", "d9", [{"name": "mundo", "value": "", "focused": True}], kind=4)))
    check(body["data"]["choices"] == [], "autocompletar sin vincular -> sin opciones (no filtra mundos ajenos)")

    # ---------------- desvincular ----------------
    e = cmd("desvincular", user="d3")
    check(e["title"] == "Cuenta desvinculada" and dc.user_for_discord("d3") is None, "/desvincular quita el vínculo")
    e = cmd("saldo", user="d3")
    check(e["title"] == "Cuenta sin vincular", "después de desvincular, el bot ya no ve la cuenta")
    _, c4 = web("POST /discord/codigo", "u1")
    cmd("vincular", user="d3", codigo=c4["code"])
    check(web("DELETE /discord") == (200, {"linked": False}) and dc.user_for_discord("d3") is None,
          "también se desvincula desde la página")

    print(f"\n{passed} pruebas OK")


run()
