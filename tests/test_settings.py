"""Pruebas de las plantillas de configuración de Minecraft.

DynamoDB se simula con moto.

Cubre: validación de cada opción, cómo se escribe server.properties (motd,
level-type por versión), la API de plantillas (máximo 10 por usuario) y que la
plantilla quepa en el user data de la instancia.

Uso: python tests/test_settings.py
"""
import base64
import json
import os
import re
import sys

import boto3
from moto import mock_aws

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey",
    "WORLDS_BUCKET": "mundos-test", "SES_FROM_ADDRESS": "avisos@spawncloud.test",
    "SITE_URL": "https://app.test",
    "LAUNCH_TEMPLATE_ID": "lt-test", "SUBNET_IDS": "subnet-test",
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


# =============================================================================
# 1) Esquema y validación (sin AWS)
# =============================================================================
import minecraft_settings as ms

check(ms.validate({}) == {}, "configuración vacía = todo por defecto")
ok = ms.validate({"difficulty": "hard", "max-players": 8, "pvp": False, "motd": "  Hola  ",
                  "ops": ["Steve", "steve", "Alex_01"], "level-seed": "12345", "gamemode": None})
check(ok == {"difficulty": "hard", "max-players": 8, "pvp": False, "motd": "Hola",
             "ops": ["Steve", "Alex_01"], "level-seed": "12345"},
      "valida, limpia espacios, quita ops repetidos (sin mayúsculas) y null = por defecto")

for bad, why in [
    ({"level-name": "otro"}, "llave no permitida (la controla Spawn Cloud)"),
    ({"rcon.password": "x"}, "rcon no configurable"),
    ({"difficulty": "imposible"}, "dificultad inexistente"),
    ({"max-players": 0}, "0 jugadores"),
    ({"max-players": 101}, "más de 100 jugadores"),
    ({"max-players": "20"}, "jugadores como texto"),
    ({"max-players": 20.5}, "jugadores con decimales"),
    ({"max-players": True}, "jugadores booleano"),
    ({"pvp": "true"}, "bool como texto"),
    ({"pvp": 1}, "bool como número"),
    ({"view-distance": 32}, "distancia de visión > 16 (RAM)"),
    ({"motd": "linea1\nlinea2"}, "motd con salto de línea (rompería server.properties)"),
    ({"motd": "x" * 60}, "motd de más de 59 caracteres"),
    ({"motd": 5}, "motd numérico"),
    ({"ops": "Steve"}, "ops como texto en vez de lista"),
    ({"ops": ["ab"]}, "nombre de jugador muy corto"),
    ({"ops": ["Steve; stop"]}, "nombre con caracteres peligrosos"),
    ({"whitelist": ["a" * 17]}, "nombre de más de 16"),
    ({"ops": ["Jugador%d" % i for i in range(31)]}, "más de 30 ops"),
]:
    try:
        ms.validate(bad)
        check(False, why)
    except ms.SettingsError:
        check(True, f"rechazado: {why}")
try:
    ms.validate({"difficulty": "x", "pvp": "y", "foo": 1})
except ms.SettingsError as e:
    check(len(e.errors) == 3, "varios errores se reportan juntos")
try:
    ms.validate(["no", "objeto"])
except ms.SettingsError:
    check(True, "settings que no es objeto -> error")

eff = ms.effective({"difficulty": "hard"})
check(eff["difficulty"] == "hard" and eff["max-players"] == 20 and eff["gamemode"] == "survival"
      and eff["ops"] == [], "effective: lo elegido + valores por defecto de Minecraft")

NEW, OLD = 1795000000, 1500000000   # 2026 y 2017
r = ms.render({"difficulty": "hard", "pvp": False, "level-type": "flat", "ops": ["Steve"]}, NEW)
p = r["properties"]
check(p["difficulty"] == "hard" and p["pvp"] == "false" and p["max-players"] == "20"
      and p["level-type"] == "minecraft:flat", "render: valores como texto de server.properties")
check(p["level-name"] == "world" and p["server-port"] == "25565",
      "render: opciones forzadas por Spawn Cloud siempre presentes")
check(r["ops"] == ["Steve"] and r["whitelist"] == [], "render: ops y whitelist aparte (van por RCON)")
check(ms.render({"level-type": "large_biomes"}, OLD)["properties"]["level-type"] == "largeBiomes",
      "render: level-type en formato viejo para versiones antes de la 1.19")
check(ms.render({}, NEW)["properties"]["level-type"] == "minecraft:normal", "level-type por defecto (nuevo)")
check(ms.render({}, OLD)["properties"]["level-type"] == "default", "level-type por defecto (viejo)")

check(ms.escape_property("Año ñ") == "A\\u00f1o \\u00f1", "motd: acentos y ñ como \\uXXXX")
check(ms.escape_property("a\\b") == "a\\\\b", "motd: diagonal invertida escapada")
check(ms.escape_property(" hola") == "\\ hola", "motd: espacio inicial conservado")
check(ms.escape_property("🎮") == "\\ud83c\\udfae", "motd: emoji como par sustituto UTF-16")
check(ms.escape_property("§6Oro") == "\\u00a76Oro", "motd: códigos de color §")
schema = ms.public_schema()
check(any(s["key"] == "level-seed" and s["newWorld"] for s in schema)
      and all("label" in s for s in schema), "esquema público para el formulario")
check(all(s["help"] for s in schema) and set(next(s for s in schema if s["key"] == "difficulty")["optionHelp"])
      == {"peaceful", "easy", "normal", "hard"}, "cada opción trae su texto de ayuda (botón de información)")


# =============================================================================
# 2) API de plantillas y user data (con AWS simulado)
# =============================================================================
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
    s3c = boto3.client("s3")
    s3c.create_bucket(Bucket="mundos-test")

    import worlds_common as mc
    import worlds_api as mundos
    import server_start as encender
    import servers_common as sc

    def api(uid, method, resource, body=None, path=None):
        r = mundos.main({
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid, "email": "ana@test.com"}}}},
            "headers": {"origin": "https://app.test"}, "routeKey": f"{method} {resource}",
            "body": json.dumps(body) if body is not None else None, "pathParameters": path,
        }, None)
        return r["statusCode"], json.loads(r["body"])

    def world(uid, wid):
        return mc.get_world(uid, wid)

    def set_balance(uid, cents):
        ddb.update_item(TableName="spawncloud", Key=mc.profile_key(uid),
                        UpdateExpression="SET balanceCents = :b",
                        ExpressionAttributeValues={":b": {"N": str(cents)}})

    _, w = api("u1", "POST", "/mundos", {"name": "Survival"})
    wid = w["worldId"]
    P = {"worldId": wid}

    import templates_api as plantillas

    def tapi(uid, method, resource, body=None, path=None, raw=None):
        r = plantillas.main({
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}},
            "headers": {"origin": "https://app.test"}, "routeKey": f"{method} {resource}",
            "body": raw if raw is not None else (json.dumps(body) if body is not None else None),
            "pathParameters": path,
        }, None)
        return r["statusCode"], json.loads(r["body"])

    ONE = "/plantillas/{templateId}"

    # ---------------- plantillas: crear, listar, editar, borrar ----------------
    st, b = tapi("u1", "GET", "/plantillas")
    check(st == 200 and b["templates"] == [] and any(s["key"] == "motd" for s in b["schema"])
          and b["maxTemplates"] == 10, "GET /plantillas: vacía al inicio, con el esquema para el formulario")
    st, b = tapi("u1", "POST", "/plantillas", {"name": "Survival difícil",
                                               "settings": {"difficulty": "hard", "max-players": 6,
                                                            "motd": "Los Primos", "whitelist": ["Ana_MX"]}})
    check(st == 201 and b["settings"]["difficulty"] == "hard" and b["settings"]["pvp"] is True
          and b["customSettings"] == {"difficulty": "hard", "max-players": 6, "motd": "Los Primos",
                                      "whitelist": ["Ana_MX"]},
          "POST /plantillas -> creada; lo no enviado queda por defecto")
    tid = b["templateId"]
    st, b = tapi("u1", "POST", "/plantillas", {"name": "Creativo", "settings": {"gamemode": "creative"}})
    check(st == 201, "segunda plantilla")
    st, b = tapi("u1", "GET", "/plantillas")
    check([x["name"] for x in b["templates"]] == ["Survival difícil", "Creativo"], "lista de plantillas del usuario")
    check(tapi("u2", "GET", "/plantillas")[1]["templates"] == [], "cada usuario ve solo sus plantillas")

    for body_, why in [
        ({"settings": {}}, "sin name"),
        ({"name": "X"}, "sin settings"),
        ({"name": None, "settings": {}}, "name null"),
        ({"name": "", "settings": {}}, "name vacío"),
        ({"name": "a" * 41, "settings": {}}, "name de más de 40"),
        ({"name": 5, "settings": {}}, "name numérico"),
        ({"name": "X", "settings": {"difficulty": "imposible"}}, "opción inválida"),
        ({"name": "X", "settings": {"level-name": "otro"}}, "opción no permitida"),
        ({"name": "X", "settings": "hard"}, "settings que no es objeto"),
    ]:
        st, b = tapi("u1", "POST", "/plantillas", body_)
        check(st == 400, f"POST /plantillas rechazado ({why}): {b['error'][:50]}")
    st, b = tapi("u1", "POST", "/plantillas", {"name": 1, "settings": {"pvp": "no", "difficulty": "x"}})
    check(st == 400 and "name" in b["error"] and "pvp" in b["error"] and "difficulty" in b["error"],
          "todos los errores juntos")
    check(tapi("u1", "POST", "/plantillas", raw="no json")[0] == 400, "body que no es JSON -> 400")

    st, b = tapi("u1", "PUT", ONE, {"name": "Survival difícil", "settings": {
        "difficulty": "hard", "max-players": 6, "motd": "Los Primos ñ", "whitelist": ["Ana_MX"],
        "white-list": True, "level-type": "flat"}}, {"templateId": tid})
    check(st == 200 and b["customSettings"]["white-list"] is True and "próxima vez" in b["message"],
          "PUT -> reemplaza la plantilla completa")
    st, b = tapi("u1", "PUT", ONE, {"name": "Sin cambios"}, {"templateId": tid})
    check(st == 400, "PUT también exige name y settings")
    check(tapi("u2", "PUT", ONE, {"name": "Robo", "settings": {}}, {"templateId": tid})[0] == 404,
          "no se puede editar la plantilla de otro usuario")
    check(tapi("u2", "DELETE", ONE, None, {"templateId": tid})[0] == 404,
          "no se puede borrar la plantilla de otro usuario")
    check(tapi("u1", "PUT", ONE, {"name": "X", "settings": {}}, {"templateId": "nope"})[0] == 404,
          "templateId con formato inválido -> 404")
    for i in range(8):
        tapi("u1", "POST", "/plantillas", {"name": f"P{i}", "settings": {}})
    st, b = tapi("u1", "POST", "/plantillas", {"name": "Once", "settings": {}})
    check(st == 409, "máximo 10 plantillas por usuario")
    extra = tapi("u1", "GET", "/plantillas")[1]["templates"][-1]["templateId"]
    check(tapi("u1", "DELETE", ONE, None, {"templateId": extra})[0] == 200, "borrar plantilla")
    check(tapi("u1", "DELETE", ONE, None, {"templateId": extra})[0] == 404, "borrar dos veces -> 404")

    # ---------------- la configuración de la plantilla llega a la instancia ----------------
    template = plantillas.get_template("u1", tid)
    rendered = ms.render(plantillas.template_settings(template), NEW)
    script = encender._user_data("01SERVERIDXXXXXXXXXXXXXXXX", sc.PLANS["basico"], "26.3",
                                 mc.world_s3_key("u1", wid), rendered)
    m = re.search(r'SETTINGS_B64="([A-Za-z0-9+/=]+)"', script)
    sent = json.loads(base64.b64decode(m.group(1)))
    check(sent["properties"]["difficulty"] == "hard" and sent["properties"]["max-players"] == "6"
          and sent["properties"]["motd"] == "Los Primos \\u00f1" and sent["whitelist"] == ["Ana_MX"]
          and sent["properties"]["white-list"] == "true",
          "user data: la plantilla viaja en base64 (sin texto del usuario en bash)")
    check("__" not in script.replace("__name__", ""), "user data: sin marcadores sin reemplazar")
    big = ms.render(ms.validate({"motd": "x" * 59, "level-seed": "y" * 64,
                                 "ops": [f"Op{i:02d}xxxxxxxxxx" for i in range(30)],
                                 "whitelist": [f"Wl{i:03d}xxxxxxxxx" for i in range(100)]}), NEW)
    # URLs prefirmadas reales miden ~1.5 KB y casi no se comprimen (firma y token)
    fake_url = "https://mundos.s3.amazonaws.com/x?" + base64.b64encode(os.urandom(1100)).decode()
    big_script = encender._user_data("01SERVERIDXXXXXXXXXXXXXXXX", sc.PLANS["alto"], "26.3",
                                     fake_url, big, "forge", "47.3.0", fake_url)
    size = len(encender.user_data_bytes(big_script))
    check(size < 16 * 1024, f"user data (gzip) con la configuración más grande cabe en 16 KB ({size} bytes)")
    _, b = api("u1", "GET", "/mundos")
    check("settings" not in b["worlds"][0], "los mundos ya no tienen configuración propia")

    # ---------------- ya no existe la importación de mundos ----------------
    st, _ = api("u1", "POST", "/mundos/{worldId}/importar", None, P)
    check(st == 404, "POST /mundos/{id}/importar ya no existe -> 404")
    check(not hasattr(mc, "upload_s3_key") and not hasattr(mc, "import_in_progress"),
          "sin código de subida de mundos")

run()
print(f"\n{passed} pruebas OK")
