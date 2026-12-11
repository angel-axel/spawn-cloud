"""Pruebas de Forge, mods y modpacks.

Modrinth y los archivos de Forge se simulan (modding._get / _post), así que no
salen a internet. AWS se simula con moto.

Cubre: versiones de Forge, búsqueda y alta de mods con dependencias, mods solo
de cliente, mundos Forge (plan y versión fija), modpacks (tope de 5, contador
atómico) y la descarga .mrpack.

Uso: python tests/test_forge.py
"""
import json
import os
import sys
import urllib.parse

import boto3
from moto import mock_aws

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey", "WORLDS_BUCKET": "mundos-test",
})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
LAMBDAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")
for _d in ("shared/python", "recharges", "server", "worlds", "templates", "modpacks"):
    sys.path.insert(0, os.path.join(LAMBDAS, _d))

passed = 0
def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1
    print("OK -", msg)


H = "b" * 128
PROMOS = {"promos": {"1.16.5-recommended": "36.2.34", "1.18.2-latest": "40.2.0",
                     "1.20.1-latest": "47.4.1", "1.20.1-recommended": "47.3.0", "26.1-latest": "62.0.1"}}
PROJECTS = {
    "CREATE": {"id": "CREATE", "slug": "create", "title": "Create", "server_side": "required", "client_side": "required"},
    "FLYWHL": {"id": "FLYWHL", "slug": "flywheel", "title": "Flywheel", "server_side": "required", "client_side": "required"},
    "JEIxxx": {"id": "JEIxxx", "slug": "jei", "title": "JEI", "server_side": "optional", "client_side": "required"},
    "MINIMP": {"id": "MINIMP", "slug": "minimap", "title": "Minimapa", "server_side": "unsupported", "client_side": "required"},
    "SHADER": {"id": "SHADER", "slug": "shaderlib", "title": "Shaders", "server_side": "unsupported", "client_side": "required"},
    "BADNAM": {"id": "BADNAM", "slug": "bad", "title": "Bad", "server_side": "required", "client_side": "optional"},
}


def version(pid, deps=(), fname=None):
    return [{"id": f"v{pid}", "version_number": "1.0", "version_type": "release",
             "files": [{"url": f"https://cdn.modrinth.com/data/{pid}/{fname or pid + '.jar'}",
                        "filename": fname or f"{pid}.jar", "primary": True, "size": 10, "hashes": {"sha512": H, "sha1": "c" * 40}}],
             "dependencies": [{"project_id": d, "dependency_type": t} for d, t in deps]}]


VERSIONS = {"CREATE": version("CREATE", [("FLYWHL", "required"), ("SHADER", "required"), ("JEIxxx", "optional")]),
            "FLYWHL": version("FLYWHL"), "JEIxxx": version("JEIxxx"), "SHADER": version("SHADER"),
            "BADNAM": version("BADNAM", fname="../../etc/passwd.jar")}
calls = []


def fake_get(url):
    calls.append(url)
    import modding
    if url == modding.FORGE_PROMOS:
        return PROMOS
    path = urllib.parse.urlparse(url).path
    if path == "/v2/search":
        return {"hits": [{"project_id": "CREATE", "slug": "create", "title": "Create", "description": "Máquinas",
                          "icon_url": "", "downloads": 9, "client_side": "required"}]}
    parts = path.split("/")
    pid = parts[3]
    if pid not in PROJECTS:
        raise modding.ModError("No se encontró en Modrinth", 404)
    if len(parts) > 4 and parts[4] == "version":
        return VERSIONS.get(pid, [])
    return PROJECTS[pid]


@mock_aws
def run():
    ddb = boto3.client("dynamodb")
    ddb.create_table(
        TableName="spawncloud",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    import modding
    modding._get = fake_get
    import fakejars
    fakejars.install(modding)
    import worlds_api as mundos

    def api(uid, method, resource, body=None, path=None, qs=None):
        r = mundos.main({
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}},
            "routeKey": f"{method} {resource}", "queryStringParameters": qs,
            "body": json.dumps(body) if body is not None else None, "pathParameters": path,
        }, None)
        return r["statusCode"], json.loads(r["body"])

    # ---------------- versiones de Forge ----------------
    st, b = api("u1", "GET", "/mods/versiones")
    check(b["versions"] == ["26.1", "1.20.1", "1.18.2"], "versiones con Forge: 1.17+, de la más nueva a la más vieja")
    check(modding.forge_for("1.20.1") == "47.3.0", "se prefiere la Forge recomendada sobre la más reciente")
    check(modding.forge_for("1.18.2") == "40.2.0", "sin recomendada, la más reciente")

    # ---------------- crear mundos ----------------
    st, b = api("u1", "POST", "/mundos", {"name": "Viejo", "loader": "forge", "version": "1.16.5"})
    check(st == 400 and "1.17" in b["error"], "Forge para Minecraft 1.16.5 -> 400 (solo 1.17+)")
    check(api("u1", "POST", "/mundos", {"name": "X", "loader": "forge"})[0] == 400, "Forge sin versión -> 400")
    check(api("u1", "POST", "/mundos", {"name": "X", "loader": "fabric"})[0] == 400, "otro loader -> 400")
    st, b = api("u1", "POST", "/mundos", {"name": "Create", "loader": "forge", "version": "1.20.1"})
    check(st == 200 and b["forgeVersion"] == "47.3.0", "crear mundo Forge 1.20.1")
    wid = b["worldId"]
    st, v = api("u1", "POST", "/mundos", {"name": "Normal"})
    vanilla = v["worldId"]
    st, b = api("u1", "GET", "/mundos")
    fw = next(w for w in b["worlds"] if w["worldId"] == wid)
    check(fw["loader"] == "forge" and fw["gameVersion"] == "1.20.1" and fw["mods"] == [],
          "la página ve loader, versión fija y mods del mundo")
    check(next(w for w in b["worlds"] if w["worldId"] == vanilla)["loader"] == "vanilla", "los demás son Vanilla")

    # ---------------- buscar ----------------
    st, b = api("u1", "GET", "/mods/buscar", qs={"worldId": wid, "q": "create"})
    check(st == 200 and b["results"][0]["projectId"] == "CREATE" and b["results"][0]["installed"] is False,
          "buscar mods en Modrinth para el mundo")
    search_url = [c for c in calls if "/search" in c][-1]
    facets = json.loads(urllib.parse.parse_qs(urllib.parse.urlparse(search_url).query)["facets"][0])
    check(["categories:forge"] in facets and ["versions:1.20.1"] in facets
          and ["server_side:required", "server_side:optional"] in facets,
          "la búsqueda filtra por Forge, por la versión del mundo y descarta mods solo de cliente")
    st, b = api("u1", "GET", "/mods/buscar", qs={"worldId": vanilla, "q": "x"})
    check(st == 409 and "Vanilla" in b["error"], "buscar mods para un mundo Vanilla -> 409")
    check(api("u2", "GET", "/mods/buscar", qs={"worldId": wid})[0] == 404, "otro usuario no puede usar mi mundo")

    # ---------------- agregar y quitar ----------------
    P = {"worldId": wid}
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "CREATE"}, P)
    check(st == 200 and b["added"] == ["Create", "Flywheel", "Shaders"],
          "agregar un mod también agrega sus dependencias obligatorias (no las opcionales)")
    mods = mundos.world_mods(mundos.get_world("u1", wid))
    shader = next(m for m in mods if m["projectId"] == "SHADER")
    check(shader.get("serverSide") == "unsupported"
          and all(f["fileName"] != "SHADER.jar" for f in modding.manifest(mods)),
          "una dependencia solo de cliente va en el modpack de los jugadores, pero no se instala en el servidor")
    check(next(m for m in mods if m["projectId"] == "FLYWHL")["dependencyOf"] == "CREATE", "se anota quién la pidió")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "CREATE"}, P)
    check(st == 409, "agregar dos veces -> 409")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "MINIMP"}, P)
    check(st == 409 and "cliente" in b["error"], "un mod que solo funciona en el cliente -> 409")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "NOEXISTE"}, P)
    check(st == 404, "mod que no existe -> 404")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "../x"}, P)
    check(st == 400, "projectId con caracteres raros -> 400")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "BADNAM"}, P)
    bad = next(m for m in mundos.world_mods(mundos.get_world("u1", wid)) if m["projectId"] == "BADNAM")
    check(st == 200 and bad["fileName"] == "BADNAM-vBADNAM.jar",
          "un nombre de archivo peligroso se reemplaza por uno seguro (se usa como ruta en la instancia)")
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "JEIxxx"}, {"worldId": vanilla})
    check(st == 409, "agregar mods a un mundo Vanilla -> 409")

    D = "/mundos/{worldId}/mods/{projectId}"
    st, b = api("u1", "DELETE", D, path={"worldId": wid, "projectId": "FLYWHL"})
    check(st == 409 and "Create" in b["error"], "no se puede quitar una dependencia que otro mod necesita")
    check(api("u1", "DELETE", D, path={"worldId": wid, "projectId": "CREATE"})[0] == 200, "quitar Create")
    check(api("u1", "DELETE", D, path={"worldId": wid, "projectId": "FLYWHL"})[0] == 200, "ahora sí se quita Flywheel")
    check(api("u1", "DELETE", D, path={"worldId": wid, "projectId": "CREATE"})[0] == 404, "quitar dos veces -> 404")

    # Con el servidor encendido no se cambian los mods
    ddb.put_item(TableName="spawncloud", Item={"pk": {"S": "USER#u1"}, "sk": {"S": "SERVER"},
                                             "status": {"S": "RUNNING"}, "worldId": {"S": wid}})
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "JEIxxx"}, P)
    check(st == 409 and "Apaga" in b["error"], "cambiar mods con el servidor encendido -> 409")
    ddb.delete_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": "SERVER"}})

    # Tope de mods
    many = [{"projectId": f"M{i:05d}", "title": f"m{i}"} for i in range(modding.MAX_MODS)]
    ddb.update_item(TableName="spawncloud", Key=mundos.world_key("u1", wid), UpdateExpression="SET modsJson = :m",
                    ExpressionAttributeValues={":m": {"S": json.dumps(many)}})
    st, b = api("u1", "POST", "/mundos/{worldId}/mods", {"projectId": "JEIxxx"}, P)
    check(st == 409 and "Máximo" in b["error"], f"máximo {modding.MAX_MODS} mods por mundo")

    # ---------------- modpacks ----------------
    modding._get = fake_get
    import modpacks_api as packs

    def papi(uid, method, resource, body=None, path=None):
        r = packs.main({"requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}},
                        "routeKey": f"{method} {resource}", "pathParameters": path,
                        "body": json.dumps(body) if body is not None else None}, None)
        return r["statusCode"], json.loads(r["body"])

    check(papi("u1", "POST", "/modpacks", {"name": "Tech", "version": "1.16.5"})[0] == 400,
          "modpack para una versión sin Forge -> 400")
    check(papi("u1", "POST", "/modpacks", {"name": "<x>", "version": "1.20.1"})[0] == 400, "nombre raro -> 400")
    st, b = papi("u1", "POST", "/modpacks", {"name": "Tech", "version": "1.20.1"})
    check(st == 201 and b["gameVersion"] == "1.20.1" and b["mods"] == [], "crear modpack")
    mp = b["modpackId"]
    MP = {"modpackId": mp}
    st, b = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "CREATE"}, MP)
    check(st == 200 and b["added"] == ["Create", "Flywheel", "Shaders"], "agregar mod al modpack (con dependencias)")
    st, b = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "JEIxxx"}, MP)
    st, b = papi("u1", "DELETE", "/modpacks/{modpackId}/mods/{projectId}", path={**MP, "projectId": "FLYWHL"})
    check(st == 409, "en el modpack tampoco se quita una dependencia en uso")
    check(papi("u2", "POST", "/modpacks/{modpackId}/mods", {"projectId": "JEIxxx"}, MP)[0] == 404,
          "otro usuario no puede tocar mi modpack")
    st, b = papi("u1", "GET", "/modpacks")
    check(len(b["modpacks"]) == 1 and len(b["modpacks"][0]["mods"]) == 4 and "1.20.1" in b["versions"],
          "listar modpacks con sus mods y las versiones con Forge")
    check("url" not in b["modpacks"][0]["mods"][0] and "sha512" not in b["modpacks"][0]["mods"][0],
          "la página no recibe URLs ni hashes")
    st, b = api("u1", "GET", "/mods/buscar", qs={"version": "1.20.1", "q": "create"})
    check(st == 200 and b["results"][0]["projectId"] == "CREATE", "buscar mods por versión (para modpacks)")
    check(api("u1", "GET", "/mods/buscar", qs={"version": "1.16.5"})[0] == 400, "buscar con versión sin Forge -> 400")

    # Crear un mundo desde el modpack: recibe una copia
    for w in mundos.list_worlds("u1"):  # espacio para un mundo más (máximo 5)
        ddb.delete_item(TableName="spawncloud", Key={"pk": w["pk"], "sk": w["sk"]})
    st, b = api("u1", "POST", "/mundos", {"name": "Fábrica", "loader": "forge", "modpackId": mp})
    check(st == 200 and b["forgeVersion"] == "47.3.0", "crear mundo Forge desde un modpack")
    w = mundos.get_world("u1", b["worldId"])
    check(w["gameVersion"]["S"] == "1.20.1" and len(mundos.world_mods(w)) == 4,
          "el mundo toma la versión y los mods del modpack")
    papi("u1", "DELETE", "/modpacks/{modpackId}/mods/{projectId}", path={**MP, "projectId": "JEIxxx"})
    check(len(mundos.world_mods(mundos.get_world("u1", b["worldId"]))) == 4,
          "editar el modpack después no cambia el mundo (tiene su copia)")
    check(api("u1", "POST", "/mundos", {"name": "X", "loader": "forge", "modpackId": "01AAAAAAAAAAAAAAAAAAAAAAAA"})[0] == 404,
          "modpack que no existe -> 404")
    # Descargar como .mrpack (formato de Modrinth)
    import base64, io, zipfile
    r = packs.main({"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
                    "routeKey": "GET /modpacks/{modpackId}/descargar", "pathParameters": MP}, None)
    check(r["statusCode"] == 200 and r["isBase64Encoded"] and r["headers"]["Content-Disposition"].endswith('.mrpack"'),
          "descargar modpack: archivo .mrpack")
    index = json.loads(zipfile.ZipFile(io.BytesIO(base64.b64decode(r["body"]))).read("modrinth.index.json"))
    check(index["formatVersion"] == 1 and index["game"] == "minecraft"
          and index["dependencies"] == {"minecraft": "1.20.1", "forge": "47.3.0"},
          ".mrpack: versión de Minecraft y de Forge")
    f0 = index["files"][0]
    check(f0["path"].startswith("mods/") and ".." not in f0["path"] and set(f0["hashes"]) == {"sha1", "sha512"}
          and f0["downloads"][0].startswith("https://cdn.modrinth.com/") and f0["env"]["server"] == "required",
          ".mrpack: cada mod con ruta segura, sha1 + sha512 y descarga de Modrinth")
    env = {f["path"]: f["env"] for f in index["files"]}
    check(env["mods/SHADER.jar"] == {"client": "required", "server": "unsupported"},
          ".mrpack: una dependencia solo de cliente la baja el jugador y no el servidor")
    # Mods guardados sin sha1 (de antes): se completan con una consulta a Modrinth
    pack = packs.get_modpack("u1", mp)
    old = [{k: v for k, v in m.items() if k != "sha1"} for m in packs.modpack_mods(pack)]
    ddb.update_item(TableName="spawncloud", Key=packs.modpack_key("u1", mp), UpdateExpression="SET modsJson = :m",
                    ExpressionAttributeValues={":m": {"S": json.dumps(old)}})
    real_post = modding._post
    modding._post = lambda url, payload: {h: {"files": [{"hashes": {"sha512": h, "sha1": "d" * 40}}]}
                                          for h in payload["hashes"]}
    r = packs.main({"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
                    "routeKey": "GET /modpacks/{modpackId}/descargar", "pathParameters": MP}, None)
    index = json.loads(zipfile.ZipFile(io.BytesIO(base64.b64decode(r["body"]))).read("modrinth.index.json"))
    check(all(f["hashes"]["sha1"] == "d" * 40 for f in index["files"]), "sha1 faltante se completa desde Modrinth")
    modding._post = real_post
    r = mundos.main({"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
                     "routeKey": "GET /mundos/{worldId}/modpack", "pathParameters": {"worldId": b["worldId"]}}, None)
    check(r["statusCode"] == 200 and r["isBase64Encoded"], "descargar los mods de un mundo como .mrpack (para jugadores)")

    # ---------------- dependencias que solo vienen en el mods.toml ----------------
    import fakejars
    def cdn(pid):
        return f"https://cdn.modrinth.com/data/{pid}/{pid}.jar"
    def proj(pid, slug, title, server="required", client="required"):
        PROJECTS[pid] = {"id": pid, "slug": slug, "title": title, "server_side": server, "client_side": client}
        VERSIONS[pid] = version(pid)
    proj("IRONSS", "irons-spells-n-spellbooks", "Iron's Spells")
    proj("PLAYAN", "playeranimator", "playerAnimator", server="unsupported")
    proj("IRLIBB", "irons-lib", "Iron's Lib")
    proj("SBLIBB", "smartbrainlib", "SmartBrainLib", server="required", client="unsupported")
    proj("ENCHNT", "enchanted-witchcraft", "Enchanted")
    proj("STATEO", "stateobserver", "StateObserver")
    proj("NOLIBS", "nolibs", "Sin libs")
    proj("BUNDLE", "bundle", "Con libs adentro")
    proj("CLIDEP", "clidep", "Con dep de cliente")
    proj("RENDER", "renderlib", "RenderLib", server="unsupported")
    proj("ECHOVD", "echoing-voids", "Echoing Voids")
    proj("FORMAT", "formations", "Formations")
    proj("CONDIT", "condicional", "Con datos condicionales")
    # Iron's Spells: Modrinth no declara nada; el mods.toml pide playeranimator e irons_lib
    fakejars.JARS[cdn("IRONSS")] = fakejars.make_jar(["irons_spellbooks"], [("playeranimator", "BOTH"),
                                                                           ("irons_lib", "BOTH")], filler=900_000)
    fakejars.JARS[cdn("PLAYAN")] = fakejars.make_jar(["playeranimator"])
    fakejars.JARS[cdn("IRLIBB")] = fakejars.make_jar(["irons_lib"])
    # Enchanted: Modrinth declara SmartBrainLib (por version_id) y el mods.toml además pide stateobserver
    VERSIONS["ENCHNT"] = version("ENCHNT")
    VERSIONS["ENCHNT"][0]["dependencies"] = [{"project_id": None, "version_id": "vSBLIBB", "dependency_type": "required"}]
    fakejars.JARS[cdn("ENCHNT")] = fakejars.make_jar(["enchanted"], [("smartbrainlib", "BOTH"), ("stateobserver", "BOTH")])
    fakejars.JARS[cdn("SBLIBB")] = fakejars.make_jar(["smartbrainlib"])
    fakejars.JARS[cdn("STATEO")] = fakejars.make_jar(["stateobserver"])
    fakejars.JARS[cdn("NOLIBS")] = fakejars.make_jar(["nolibs"], [("librarynotonmodrinth", "BOTH")])
    fakejars.JARS[cdn("BUNDLE")] = fakejars.make_jar(["bundle"], [("innerlib", "BOTH")], bundled=["innerlib"])
    fakejars.JARS[cdn("CLIDEP")] = fakejars.make_jar(["clidep"], [("renderlib", "CLIENT")])
    fakejars.JARS[cdn("RENDER")] = fakejars.make_jar(["renderlib"])
    # Echoing Voids: ni Modrinth ni el mods.toml declaran Formations, pero sus estructuras usan
    # el tipo "formations:simple" (lo que en producción dejó el servidor colgado al cargar el mundo)
    fakejars.JARS[cdn("ECHOVD")] = fakejars.make_jar(["echovoids"], data={
        "data/echovoids/worldgen/structure/green_ruins_1.json": '{"type": "formations:simple", "biomes": "#minecraft:is_overworld"}',
        "data/echovoids/worldgen/structure/tower.json": '{"type": "minecraft:jigsaw"}',
        "data/echovoids/worldgen/configured_feature/rock.json": '{"type": "echovoids:rock"}'})
    fakejars.JARS[cdn("FORMAT")] = fakejars.make_jar(["formations"])
    fakejars.JARS[cdn("CONDIT")] = fakejars.make_jar(["condicional"], data={
        "data/condicional/worldgen/structure/x.json": '{"forge:conditions": [{"type": "forge:mod_loaded", "modid": "otro"}], "type": "otro:thing"}'})
    real_get = modding._get
    def get_with_versions(url):
        path = urllib.parse.urlparse(url).path
        if path.startswith("/v2/version/"):
            vid = path.rsplit("/", 1)[1]
            return {"id": vid, "project_id": vid[1:]}
        if path == "/v2/search":
            return {"hits": []}
        parts = path.split("/")
        if len(parts) > 3:  # buscar por slug, como Modrinth
            slug_hit = next((p for p in PROJECTS.values() if p["slug"] == parts[3]), None)
            if slug_hit and parts[3] not in PROJECTS:
                return PROJECTS[slug_hit["id"]] if len(parts) == 4 else VERSIONS[slug_hit["id"]]
        return real_get(url)
    modding._get = get_with_versions
    st, bb = papi("u1", "POST", "/modpacks", {"name": "Magia", "version": "1.20.1"})
    MG = {"modpackId": bb["modpackId"]}
    fakejars.RANGE_CALLS.clear()
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "IRONSS"}, MG)
    check(st == 200 and sorted(bb["added"]) == ["Iron's Lib", "Iron's Spells", "playerAnimator"],
          "mods.toml: agrega las dependencias que Modrinth no declara (playeranimator, irons_lib)")
    mg_mods = packs.modpack_mods(packs.get_modpack("u1", MG["modpackId"]))
    check(next(m for m in mg_mods if m["projectId"] == "PLAYAN").get("serverSide") is None,
          "si el mods.toml la exige en los dos lados, se instala en el servidor aunque Modrinth diga que no")
    irons_reads = [c for c in fakejars.RANGE_CALLS if "IRONSS" in c[0]]
    check(len(irons_reads) <= 3 and len(fakejars.JARS[cdn("IRONSS")]) > 3 * modding.JAR_BLOCK,
          "lee solo el pedazo del jar que trae el mods.toml (Range), no el jar completo")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "ENCHNT"}, MG)
    check(st == 200 and sorted(bb["added"]) == ["Enchanted", "SmartBrainLib", "StateObserver"],
          "dependencias declaradas solo con version_id y las del mods.toml se agregan")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "NOLIBS"}, MG)
    check(st == 409 and "librarynotonmodrinth" in bb["error"],
          "si una dependencia obligatoria no existe en Modrinth, el mod se rechaza (sin ella Forge no arranca)")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "BUNDLE"}, MG)
    check(st == 200 and bb["added"] == ["Con libs adentro"], "una librería que el jar trae adentro (jar-in-jar) no se pide aparte")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "ECHOVD"}, MG)
    check(st == 200 and sorted(bb["added"]) == ["Echoing Voids", "Formations"],
          "datos de mundo que usan el registro de otro mod (formations:simple) -> esa dependencia se agrega")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "CONDIT"}, MG)
    check(st == 200 and bb["added"] == ["Con datos condicionales"],
          "datos con condición (solo si otro mod está) no vuelven obligatorio a ese mod")
    st, bb = papi("u1", "POST", "/modpacks/{modpackId}/mods", {"projectId": "CLIDEP"}, MG)
    mg_mods = packs.modpack_mods(packs.get_modpack("u1", MG["modpackId"]))
    render = next(m for m in mg_mods if m["projectId"] == "RENDER")
    check(st == 200 and render.get("serverSide") == "unsupported",
          "una dependencia que el mods.toml pide solo en cliente no va al servidor")
    r = packs.main({"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u1"}}}},
                    "routeKey": "GET /modpacks/{modpackId}/descargar", "pathParameters": MG}, None)
    env = {f["path"]: f["env"] for f in json.loads(zipfile.ZipFile(io.BytesIO(base64.b64decode(r["body"])))
                                                  .read("modrinth.index.json"))["files"]}
    check(env["mods/SBLIBB.jar"]["client"] == "required",
          ".mrpack: SmartBrainLib (Modrinth dice 'no va en el cliente') sí lo baja el jugador por ser dependencia")
    modding._get = real_get

    check(papi("u1", "PATCH", "/modpacks/{modpackId}", {"name": "Tech 2"}, MP)[0] == 200, "renombrar modpack")
    check(papi("u1", "DELETE", "/modpacks/{modpackId}", path=MP)[0] == 200, "borrar modpack")
    check(mundos.get_world("u1", b["worldId"]) is not None, "borrar el modpack no borra los mundos creados con él")
    for i in range(packs.MAX_MODPACKS):
        papi("u1", "POST", "/modpacks", {"name": f"P{i}", "version": "1.20.1"})
    check(papi("u1", "POST", "/modpacks", {"name": "Uno más", "version": "1.20.1"})[0] == 409,
          f"máximo {packs.MAX_MODPACKS} modpacks")
    check(packs.MAX_MODPACKS == 5 and len(packs.list_modpacks("u1")) == 5, "el tope es 5 por usuario")
    otro = packs.list_modpacks("u1")[0]["sk"]["S"].removeprefix("MODPACK#")
    check(papi("u1", "DELETE", "/modpacks/{modpackId}", path={"modpackId": otro})[0] == 200
          and papi("u1", "DELETE", "/modpacks/{modpackId}", path={"modpackId": otro})[0] == 404,
          "borrar dos veces el mismo modpack no descuenta dos veces")
    check(papi("u1", "POST", "/modpacks", {"name": "Hueco", "version": "1.20.1"})[0] == 201
          and papi("u1", "POST", "/modpacks", {"name": "Otro", "version": "1.20.1"})[0] == 409,
          "al borrar uno se libera exactamente un lugar")
    prof = packs.dynamodb.get_item(TableName=packs.TABLE_NAME, Key=packs._profile_key("u1"))["Item"]
    check(prof["modpackCount"]["N"] == "5", "el contador del perfil coincide con los modpacks guardados")

    # Modrinth caído
    modding._get = lambda url: (_ for _ in ()).throw(modding.ModError("Modrinth no respondió.", 503))
    st, b = api("u1", "GET", "/mods/buscar", qs={"version": "1.20.1", "q": "x"})
    check(st == 503, "si Modrinth no responde -> 503 con mensaje claro")

    print(f"\n{passed} pruebas OK")


run()
