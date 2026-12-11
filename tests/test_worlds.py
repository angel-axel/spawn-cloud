"""Pruebas de mundos, copias de seguridad y almacenamiento.

S3, DynamoDB y SES se simulan con moto.

Cubre: alta y borrado de mundos, copias manuales y automáticas (cada 5 a 60
minutos, solo se guarda la última), regla de espacio, guardados que sube la
instancia, reserva y renovación de GB, y la limpieza cuando vence sin saldo.

Uso: python tests/test_worlds.py
"""
import json
import os
import sys
import time

import boto3
from moto import mock_aws

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey",
    "WORLDS_BUCKET": "mundos-test", "SES_FROM_ADDRESS": "avisos@spawncloud.test",
    "SITE_URL": "https://app.test",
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
            {"AttributeName": "backupShard", "AttributeType": "S"}, {"AttributeName": "nextBackupAt", "AttributeType": "N"},
            {"AttributeName": "storageShard", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {"IndexName": "BackupIndex",
             "KeySchema": [{"AttributeName": "backupShard", "KeyType": "HASH"},
                           {"AttributeName": "nextBackupAt", "KeyType": "RANGE"}],
             "Projection": {"ProjectionType": "KEYS_ONLY"}},
            {"IndexName": "StorageIndex",
             "KeySchema": [{"AttributeName": "storageShard", "KeyType": "HASH"}],
             "Projection": {"ProjectionType": "KEYS_ONLY"}},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    s3c = boto3.client("s3")
    s3c.create_bucket(Bucket="mundos-test")
    boto3.client("sesv2").create_email_identity(EmailIdentity="spawncloud.test")

    import worlds_common as mc
    # Escala de prueba: 1 "GB" = 1,000 bytes (misma lógica, sin crear cientos de MB)
    mc.GB = 1000
    mc.FREE_BYTES = mc.GB
    import worlds_api as mundos
    import world_saved as guardado
    import world_scheduled_backups as copias
    import storage_renewal as renov

    emails = []
    real_send = mc.ses.send_email
    def spy_send(**kw):
        emails.append(kw)
        return real_send(**kw)
    mc.ses.send_email = spy_send

    def api(uid, method, resource, body=None, path=None, email="ana@test.com"):
        r = mundos.main({
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid, "email": email}}}},
            "headers": {"origin": "https://app.test"}, "routeKey": f"{method} {resource}",
            "body": json.dumps(body) if body is not None else None, "pathParameters": path,
        }, None)
        return r["statusCode"], json.loads(r["body"])

    save_ts = {"n": 1_700_000_000_000}

    def upload_save(uid, wid, size, ts=None, body=None, final=True):
        """Simula a la instancia: sube a sessions/ y llega el evento de S3.
        final=True es el guardado al terminar (mundo principal); False, un autoguardado."""
        if ts is None:
            save_ts["n"] += 1000
            ts = save_ts["n"]
        # Cada mundo "corre" en una instancia con su puente INSTANCE# (como en server_start)
        iid = "i-" + format(abs(hash((uid, wid))) % 16**17, "017x")
        ddb.put_item(TableName="spawncloud", Item={"pk": {"S": f"INSTANCE#{iid}"}, "sk": {"S": "SERVER"},
                                                 "userId": {"S": uid}, "worldId": {"S": wid}})
        key = f"sessions/AROATESTROLEID:{iid}/{ts}{'.final' if final else ''}.tar.zst"
        s3c.put_object(Bucket="mundos-test", Key=key, Body=body if body is not None else os.urandom(size))
        res = guardado.main({"Records": [{"s3": {"object": {"key": key, "size": size}}}]}, None)
        # La copia a world.tar.zst dispara su propio evento (moto no lo hace solo)
        wk = mc.world_s3_key(uid, wid)
        if res.get("guardado"):
            head = s3c.head_object(Bucket="mundos-test", Key=wk)
            guardado.main({"Records": [{"s3": {"object": {"key": wk, "size": size, "eTag": head["ETag"]}}}]}, None)
        return res

    def save_world(uid, wid, size):
        res = upload_save(uid, wid, size)
        assert res.get("guardado") == 1, res

    def set_profile(uid, **f):
        expr = "SET " + ", ".join(f"#{k} = :{k}" for k in f)
        ddb.update_item(TableName="spawncloud", Key=mc.profile_key(uid), UpdateExpression=expr,
                        ExpressionAttributeNames={f"#{k}": k for k in f},
                        ExpressionAttributeValues={f":{k}": ({"N": str(v)} if isinstance(v, int) else {"S": v}) for k, v in f.items()})

    def force_due(uid, wid):
        ddb.update_item(TableName="spawncloud", Key=mc.world_key(uid, wid),
                        UpdateExpression="SET nextBackupAt = :n", ExpressionAttributeValues={":n": {"N": "1"}})

    def balance(uid):
        return mc.num(mc.get_profile(uid), "balanceCents")

    GB = mc.GB
    MB = GB // 1000

    # ---------------- mundos ----------------
    st, b = api("u1", "POST", "/mundos", {"name": "Survival"})
    check(st == 200 and b["name"] == "Survival", "crear mundo")
    w1 = b["worldId"]
    check(mc.txt(mc.get_profile("u1"), "email") == "ana@test.com", "el correo del login se guarda en el perfil")
    check(api("u1", "POST", "/mundos", {"name": "<script>"})[0] == 400, "nombre con caracteres raros -> 400")
    for i in range(4):
        api("u1", "POST", "/mundos", {"name": f"Mundo {i}"})
    check(api("u1", "POST", "/mundos", {"name": "Sexto"})[0] == 409, "máximo 5 mundos")
    st, b = api("u1", "GET", "/mundos")
    check(st == 200 and len(b["worlds"]) == 5 and b["storage"]["freeGb"] == 1 and b["storage"]["limitGb"] == 1,
          "listar mundos y almacenamiento (1 GB gratis, tope inicial 1 GB)")
    for w in b["worlds"][1:]:
        api("u1", "DELETE", "/mundos/{worldId}", path={"worldId": w["worldId"]})
    check(len(api("u1", "GET", "/mundos")[1]["worlds"]) == 1, "borrar mundos")
    check(api("u2", "GET", "/mundos")[1]["worlds"] == [], "otro usuario no ve mis mundos")
    check(api("u2", "DELETE", "/mundos/{worldId}", path={"worldId": w1})[0] == 404, "otro usuario no puede borrar mi mundo")

    # ---------------- evento de S3: tamaño del mundo ----------------
    save_world("u1", w1, 300 * MB)
    w = mc.get_world("u1", w1)
    check(mc.num(w, "sizeBytes") == 300 * MB and "lastSavedAt" in w, "evento de S3 anota tamaño del mundo (300 MB)")
    guardado.main({"Records": [{"s3": {"object": {"key": "worlds/u1/NOEXISTE00000000000000000/world.tar.zst", "size": 5}}}]}, None)
    check(True, "guardado de un mundo borrado se ignora sin fallar")
    guardado.main({"Records": [{"s3": {"object": {"key": f"worlds/u1/{w1}/world.tar.zst.tmp", "size": 5}}}]}, None)
    check(mc.num(mc.get_world("u1", w1), "sizeBytes") == 300 * MB, "el archivo .tmp no cuenta")

    # ---------------- copia manual (solo con el servidor RUNNING en ese mundo) ----------------
    def server(uid, wid, status="RUNNING"):
        ddb.put_item(TableName="spawncloud", Item={"pk": {"S": f"USER#{uid}"}, "sk": {"S": "SERVER"},
                                                   "status": {"S": status}, "worldId": {"S": wid}})
    def no_server(uid):
        ddb.delete_item(TableName="spawncloud", Key={"pk": {"S": f"USER#{uid}"}, "sk": {"S": "SERVER"}})
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})
    check(st == 409 and "servidor encendido" in b["error"], "copia manual con el servidor apagado -> 409")
    server("u1", w1, "STARTING")
    check(api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})[0] == 409,
          "copia manual mientras arranca (STARTING) -> 409")
    st, b = api("u1", "POST", "/mundos", {"name": "Vacío"})
    w_empty = b["worldId"]
    server("u1", w_empty)
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w_empty})
    check(st == 409 and "cada 5 minutos" in b["error"],
          "copia de una partida que todavía no se autoguarda -> 409 que explica cuándo se puede")
    check(api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})[0] == 409,
          "con el servidor encendido en OTRO mundo, este no acepta copia manual")
    no_server("u1")
    api("u1", "DELETE", "/mundos/{worldId}", path={"worldId": w_empty})
    server("u1", w1)
    st, b = api("u1", "GET", "/mundos")
    check(next(x for x in b["worlds"] if x["worldId"] == w1)["running"] is True, "la página sabe qué mundo está encendido")
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {"label": "antes del dragón"}, {"worldId": w1})
    check(st == 200, "copia manual (300 MB + 300 MB = 600 MB, cabe en 1 GB)")
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})
    check(st == 200, "segunda copia manual (900 MB)")
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})
    check(st == 409 and "disponibles" in b["error"], "tercera copia: 1.2 GB > 1 GB disponible -> 409")
    check(not emails, "las copias manuales fallidas no mandan correo (el usuario ya ve el error)")
    no_server("u1")

    # ---------------- reservar GB (prepago) ----------------
    R = "/almacenamiento/reservar"
    check(api("u1", "POST", R, {"gb": 0})[0] == 400, "reservar 0 GB -> 400")
    check(api("u1", "POST", R, {"gb": 200})[0] == 400, "reservar 200 GB -> 400")
    check(api("u1", "POST", R, {"gb": "2"})[0] == 400, "gb como texto -> 400")
    st, b = api("u1", "POST", R, {"gb": 2})
    check(st == 402 and "Saldo insuficiente" in b["error"], "sin saldo no se reserva (402)")
    set_profile("u1", balanceCents=10000)
    now = int(time.time())
    st, b = api("u1", "POST", R, {"gb": 2})
    prof = mc.get_profile("u1")
    check(st == 200 and b["charged"] == 4.0 and balance("u1") == 9600, "reservar 2 GB descuenta $4 del saldo primero")
    check(b["limitGb"] == 3 and mc.num(prof, "storageExtraGb") == 2, "límite = 1 GB gratis + 2 reservados")
    end1 = mc.num(prof, "storagePeriodEnd")
    check(abs(end1 - (now + mc.PERIOD_SECONDS)) < 5, "la reserva dura 30 días desde la primera compra")
    check(mc.txt(prof, "storageShard") == "HAS", "entra al índice de renovación")
    check(len(mc._query_prefix("u1", "STORAGE#")) == 1, "la compra queda registrada (auditoría)")

    # A la mitad del periodo: se cobra proporcional y vence el mismo día
    set_profile("u1", storagePeriodEnd=now + mc.PERIOD_SECONDS // 2)
    st, b = api("u1", "GET", "/mundos")
    check(b["storage"]["priceNextGb"] == 1.0, "a la mitad del periodo, 1 GB cuesta la mitad ($1)")
    st, b = api("u1", "POST", R, {"gb": 1})
    prof = mc.get_profile("u1")
    check(st == 200 and b["charged"] == 1.0 and balance("u1") == 9500, "compra a la mitad: cobro proporcional")
    check(mc.num(prof, "storagePeriodEnd") == now + mc.PERIOD_SECONDS // 2 and b["extraGb"] == 3,
          "el GB nuevo vence en la fecha de la primera compra")
    st, b = api("u1", "POST", R, {"gb": 97})
    check(st == 400, "no se pasa de 100 GB en total")

    server("u1", w1)
    st, b = api("u1", "POST", "/mundos/{worldId}/copias", {}, {"worldId": w1})
    check(st == 200, "con GB reservados la tercera copia sí cabe")
    no_server("u1")

    # GB a renovar
    RN = "/almacenamiento/renovacion"
    check(api("u1", "PUT", RN, {"renewGb": 5})[0] == 400, "renovar con más de lo reservado -> 400 (eso es comprar)")
    st, b = api("u1", "PUT", RN, {"renewGb": 0})
    check(st == 409 and "Usas" in b["error"], "no se puede bajar a menos de lo que se usa (1.2 GB)")
    st, b = api("u1", "PUT", RN, {"renewGb": 1})
    check(st == 200 and b["renewCost"] == 2.0, "renovar con 1 GB: $2 al vencer")
    st, b = api("u1", "GET", "/mundos")
    check(b["storage"]["renewGb"] == 1 and b["storage"]["minRenewGb"] == 1 and b["storage"]["renewChosenGb"] == 1,
          "la página ve los GB a renovar")

    # ---------------- configuración de copias automáticas ----------------
    p = {"worldId": w1}
    check(api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 7}, p)[0] == 400, "cada 7 min -> 400 (múltiplos de 5)")
    check(api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 65}, p)[0] == 400, "cada 65 min -> 400 (máximo 60)")
    check(api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": "cinco"}, p)[0] == 400, "intervalo como texto -> 400")
    check(api("u1", "GET", "/mundos")[1]["options"]["intervalsMinutes"] == [0] + list(range(5, 61, 5)),
          "la página recibe las opciones: desactivadas o de 5 a 60 minutos")
    st, b = api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 0}, p)
    check(st == 400 and "ya están desactivadas" in b["error"], "desactivar lo que ya está desactivado no registra nada")
    st, _ = api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 5}, p)
    check(st == 200 and mc.txt(mc.get_world("u1", w1), "backupShard") == "SCHEDULED",
          "cada 5 min -> entra al índice de copias programadas")

    # borrar las manuales para probar la rotación limpia
    for bk in mc.list_backups("u1", w1):
        mc.delete_backup("u1", bk)

    # ---------------- copias programadas: solo la más reciente ----------------
    res = copias.main({}, None)
    autos = [b for b in mc.list_backups("u1", w1) if mc.txt(b, "kind") == "auto"]
    check(res.get("copiado") == 1 and len(autos) == 1, "1ª copia automática")
    nxt = mc.num(mc.get_world("u1", w1), "nextBackupAt")
    check(time.time() + 3 * 60 < nxt <= time.time() + 5 * 60, "la siguiente queda en ~5 min (con margen para el scheduler)")
    check(copias.main({}, None) == {"due": 0}, "si no toca, no hace nada")

    force_due("u1", w1)
    res = copias.main({}, None)
    check(res.get("sin cambios") == 1, "mundo sin cambios desde la última copia -> no copia (ahorra espacio)")

    save_world("u1", w1, 300 * MB); force_due("u1", w1)
    first = [b for b in mc.list_backups("u1", w1) if mc.txt(b, "kind") == "auto"][0]
    res = copias.main({}, None)
    autos = [b for b in mc.list_backups("u1", w1) if mc.txt(b, "kind") == "auto"]
    check(res.get("copiado") == 1 and len(autos) == 1 and autos[0]["sk"] != first["sk"],
          "la nueva copia automática reemplaza a la anterior (solo se guarda una)")
    keys = {o["Key"] for o in s3c.list_objects_v2(Bucket="mundos-test", Prefix=f"worlds/u1/{w1}/backups/").get("Contents", [])}
    check(len(keys) == 1, "en S3 también queda solo 1 copia")

    # Dos vueltas que se enciman (una copia grande tarda más de 5 min): solo una procesa el mundo
    save_world("u1", w1, 300 * MB); force_due("u1", w1)
    due = copias._due_worlds(int(time.time()))
    check(copias.process_world(due[0], int(time.time())) == "copiado"
          and copias.process_world(due[0], int(time.time())) == "en otra vuelta",
          "si otra vuelta ya tomó el mundo, no sale una segunda copia")

    # ---------------- regla de espacio + correo ----------------
    # Mundo de 300 MB + 1 copia de 300 MB. Tope 1 GB, el mundo crece a 600 MB:
    # 600 + 300 (la copia vieja sigue hasta que exista la nueva) + 600 = 1.5 GB;
    # contando lo que se libera al reemplazarla: 1.2 GB > 1 GB -> falla
    set_profile("u1", storageExtraGb=0)  # solo el GB gratis
    save_world("u1", w1, 600 * MB); force_due("u1", w1)
    res = copias.main({}, None)
    w = mc.get_world("u1", w1)
    check(res.get("sin espacio") == 1 and "disponibles" in mc.txt(w, "lastBackupError"), "no cabe -> no copia y guarda el motivo")
    check(len(emails) == 1 and emails[0]["Destination"]["ToAddresses"] == ["ana@test.com"]
          and emails[0]["FromEmailAddress"] == "avisos@spawncloud.test", "manda correo por SES al usuario")
    body_txt = emails[0]["Content"]["Simple"]["Body"]["Text"]["Data"]
    check("Borrar copias" in body_txt and "Reservar más GB" in body_txt and "https://app.test" in body_txt,
          "el correo pide borrar copias o reservar más GB, con link")
    check(len([b for b in mc.list_backups("u1", w1) if mc.txt(b, "kind") == "auto"]) == 1,
          "al fallar NO se borra la copia que ya había")
    force_due("u1", w1); copias.main({}, None)
    check(len(emails) == 1, "máximo un correo al día (no hace spam)")

    # El mundo baja a 400 MB: 400 + 300 - 300 (se reemplaza) + 400 = 800 MB -> cabe
    save_world("u1", w1, 400 * MB); force_due("u1", w1)
    res = copias.main({}, None)
    check(res.get("copiado") == 1 and mc.txt(mc.get_world("u1", w1), "lastBackupError") is None,
          "la regla cuenta lo que se libera al reemplazar: ahora sí cabe y se limpia el error")
    check(mc.storage_used("u1") <= GB, "el espacio total nunca pasa del límite")

    # Mundos de antes del cambio: backupIntervalHours se lee como una copia por hora
    ddb.update_item(TableName="spawncloud", Key=mc.world_key("u1", w1),
                    UpdateExpression="SET backupIntervalHours = :h REMOVE backupIntervalMinutes",
                    ExpressionAttributeValues={":h": {"N": "12"}})
    check(api("u1", "GET", "/mundos")[1]["worlds"][0]["backupIntervalMinutes"] == 60,
          "un mundo con el intervalo viejo (horas) queda en cada 60 minutos")
    api("u1", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 5}, p)
    wraw = mc.get_world("u1", w1)
    check("backupIntervalHours" not in wraw and mc.num(wraw, "backupIntervalMinutes") == 5,
          "al guardar el intervalo se borra el campo viejo")

    # ---------------- guardados que sube la instancia (incoming/) ----------------
    # Ahora: mundo 400 MB + 1 copia 400 MB = 800 MB de 1 GB -> el mundo puede pesar hasta 600 MB
    st, b = api("u1", "GET", "/mundos")
    wpub = b["worlds"][0]
    check(wpub["maxSizeGb"] == 0.6 and not wpub["sizeWarning"], "máximo del mundo = 1 GB - copias (600 MB); 400 < 75%")
    save_world("u1", w1, 460 * MB)
    st, b = api("u1", "GET", "/mundos")
    check(b["worlds"][0]["sizeWarning"], "al 75% del máximo (460 de 600 MB) se marca la advertencia")
    good = s3c.get_object(Bucket="mundos-test", Key=mc.world_s3_key("u1", w1))["Body"].read()
    check(len(good) == 460 * MB, "el guardado aceptado se copia a world.tar.zst")
    check(not s3c.list_objects_v2(Bucket="mundos-test", Prefix="sessions/").get("KeyCount"),
          "la carpeta de la sesión queda vacía después de procesar")

    n_emails = len(emails)
    ddb.update_item(TableName="spawncloud", Key=mc.profile_key("u1"), UpdateExpression="REMOVE lastStorageEmailAt")
    res = upload_save("u1", w1, 700 * MB)
    w = mc.get_world("u1", w1)
    after = s3c.get_object(Bucket="mundos-test", Key=mc.world_s3_key("u1", w1))["Body"].read()
    check(res.get("rechazado") == 1 and after == good, "guardado de 700 MB > 600 MB: se descarta y queda la versión anterior")
    check(mc.num(w, "sizeBytes") == 460 * MB and mc.num(w, "lastSaveRejectedBytes") == 700 * MB,
          "se anota el guardado rechazado (para la página)")
    check(len(emails) == n_emails + 1 and "no se pudo guardar" in emails[-1]["Content"]["Simple"]["Subject"]["Data"],
          "correo: tu mundo no se pudo guardar")
    st, b = api("u1", "GET", "/mundos")
    check(b["worlds"][0]["lastSaveRejectedAt"] and b["worlds"][0]["lastSaveRejectedGb"] == 0.7,
          "la página ve el guardado rechazado")
    res = upload_save("u1", w1, 100 * MB, ts=1_600_000_000_000)
    check(res.get("viejo") == 1 and mc.num(mc.get_world("u1", w1), "sizeBytes") == 460 * MB,
          "un guardado más viejo que el último aceptado se descarta (eventos desordenados)")
    save_world("u1", w1, 450 * MB)
    check("lastSaveRejectedAt" not in mc.get_world("u1", w1), "un guardado aceptado limpia el aviso de rechazo")
    res = guardado.main({"Records": [{"s3": {"object": {"key": "sessions/x/../1.tar.zst", "size": 5}}}]}, None)
    check(res.get("ignorado") == 1, "llave de sesión con formato raro se ignora")
    res = guardado.main({"Records": [{"s3": {"object": {"key": "sessions/AROAX:i-0123456789abcdef0/5.tar.zst",
                                                         "size": 5}}}]}, None)
    check(res.get("sin sesión") == 1, "guardado de una instancia sin puente se descarta")

    # ---------------- restaurar ----------------
    set_profile("u1", storageExtraGb=4)
    backup = mc.list_backups("u1", w1)[0]
    bid = mc.txt(backup, "sk").split("#")[2]
    backup_bytes = s3c.get_object(Bucket="mundos-test", Key=mc.txt(backup, "s3Key"))["Body"].read()
    save_world("u1", w1, 123 * MB)  # el mundo cambió después de la copia
    st, b = api("u1", "POST", "/mundos/{worldId}/copias/{backupId}/restaurar", None, {"worldId": w1, "backupId": bid})
    restored = s3c.get_object(Bucket="mundos-test", Key=mc.world_s3_key("u1", w1))["Body"].read()
    check(st == 200 and restored == backup_bytes, "restaurar: el mundo vuelve a ser la copia")
    check(b["safetyBackupId"] and any(mc.txt(x, "label") == "Antes de restaurar" for x in mc.list_backups("u1", w1)),
          "antes de restaurar se guarda una copia del mundo actual")
    check(api("u1", "POST", "/mundos/{worldId}/copias/{backupId}/restaurar", None,
              {"worldId": w1, "backupId": "01AAAAAAAAAAAAAAAAAAAAAAAA"})[0] == 404, "restaurar copia inexistente -> 404")

    # mundo en uso: no se puede restaurar ni borrar
    ddb.put_item(TableName="spawncloud", Item={"pk": {"S": "USER#u1"}, "sk": {"S": "SERVER"},
                                             "status": {"S": "RUNNING"}, "worldId": {"S": w1}})
    check(api("u1", "POST", "/mundos/{worldId}/copias/{backupId}/restaurar", None,
              {"worldId": w1, "backupId": bid})[0] == 409, "no se restaura un mundo en uso")
    check(api("u1", "DELETE", "/mundos/{worldId}", path={"worldId": w1})[0] == 409, "no se borra un mundo en uso")
    ddb.delete_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": "SERVER"}})

    # ---------------- renovación y vencimiento ----------------
    def make_world(uid, name, size, saved_at):
        wid = mundos.new_ulid()
        ddb.put_item(TableName="spawncloud", Item={
            **mc.world_key(uid, wid), "name": {"S": name}, "sizeBytes": {"N": str(size)},
            "lastSavedAt": {"N": str(saved_at)}, "createdAt": {"N": "1"}})
        s3c.put_object(Bucket="mundos-test", Key=mc.world_s3_key(uid, wid), Body=b"x")
        return wid

    now = int(time.time())
    # Vencido con saldo: se cobra otro periodo
    set_profile("u9", email="beto@test.com", balanceCents=1000, storageExtraGb=2,
                storagePeriodEnd=now - 60, storageShard="HAS")
    make_world("u9", "Grande", 2 * GB + 500 * MB, now)
    check(renov.process_user("u9", now) == "renovado", "venció con saldo -> se renueva")
    prof = mc.get_profile("u9")
    check(balance("u9") == 600 and mc.num(prof, "storagePeriodEnd") == now - 60 + mc.PERIOD_SECONDS,
          "renovar 2 GB cobra $4 y el periodo sigue desde la fecha anterior")
    check(renov.process_user("u9", now) == "vigente", "ya renovado: no cobra dos veces")

    # Aviso 3 días antes si el saldo no alcanzará (uno por periodo)
    set_profile("u9", balanceCents=100, storagePeriodEnd=now + 2 * 86400)
    n_emails = len(emails)
    check(renov.process_user("u9", now) == "avisado" and len(emails) == n_emails + 1
          and "por vencer" in emails[-1]["Content"]["Simple"]["Subject"]["Data"], "aviso por correo antes de vencer")
    check(renov.process_user("u9", now) == "vigente" and len(emails) == n_emails + 1, "el aviso no se repite")

    # Vencido sin saldo con el servidor encendido: se espera
    set_profile("u9", storagePeriodEnd=now - 1)
    ddb.put_item(TableName="spawncloud", Item={"pk": {"S": "USER#u9"}, "sk": {"S": "SERVER"}, "status": {"S": "RUNNING"}})
    check(renov.process_user("u9", now) == "pendiente (servidor encendido)", "no se borra nada con el servidor encendido")
    ddb.delete_item(TableName="spawncloud", Key={"pk": {"S": "USER#u9"}, "sk": {"S": "SERVER"}})

    # Vencido sin saldo: queda solo el mundo más reciente que quepa en 1 GB
    make_world("u9", "Chico", 500 * MB, now - 100)
    make_world("u9", "Viejo", 300 * MB, now - 900)
    gid = [mc.txt(w, "sk")[6:] for w in mc.list_worlds("u9") if mc.txt(w, "name") == "Grande"][0]
    ddb.put_item(TableName="spawncloud", Item={**mc.backup_key("u9", gid, "01BACKUP0000000000000000000"[:26]),
                                             "sizeBytes": {"N": "100"}, "s3Key": {"S": "worlds/u9/x/backups/b.tar.zst"},
                                             "kind": {"S": "manual"}, "label": {"S": "b"}})
    check(renov.process_user("u9", now) == "limpiado", "venció sin saldo -> limpieza")
    left = [mc.txt(w, "name") for w in mc.list_worlds("u9")]
    prof = mc.get_profile("u9")
    check(left == ["Chico"], "queda solo el mundo más reciente que cabe en 1 GB (el de 2.5 GB se borra)")
    check(not mc.list_backups("u9"), "se borran todas las copias")
    check(mc.num(prof, "storageExtraGb") == 0 and "storageShard" not in prof and "storagePeriodEnd" not in prof,
          "regresa al GB gratis y sale del índice")
    body_txt = emails[-1]["Content"]["Simple"]["Body"]["Text"]["Data"]
    check("Grande" in body_txt and "Viejo" in body_txt, "el correo dice qué mundos se borraron")
    check(renov.process_user("u9", now) == "sin reserva", "después ya no hay nada que procesar")

    # Renovar con 0 GB cuando lo usado ya cabe en el gratis
    set_profile("u8", balanceCents=0, storageExtraGb=3, storageRenewGb=0, storagePeriodEnd=now - 1, storageShard="HAS")
    check(renov.process_user("u8", now) == "terminado" and mc.num(mc.get_profile("u8"), "storageExtraGb") == 0,
          "renovar con 0 GB y usar menos de 1 GB: termina sin cobrar ni borrar")

    # Si bajó los GB a renovar pero luego llenó más, se renueva lo necesario
    set_profile("u7", balanceCents=1000, storageExtraGb=3, storageRenewGb=1, storagePeriodEnd=now - 1, storageShard="HAS")
    make_world("u7", "Lleno", 2 * GB + 1, now)
    check(renov.process_user("u7", now) == "renovado" and mc.num(mc.get_profile("u7"), "storageExtraGb") == 2
          and balance("u7") == 600, "renueva al menos lo que ocupa (2 GB) aunque eligió 1")
    res = renov.main({}, None)
    check(res.get("vigente", 0) >= 1, "la Lambda recorre a los usuarios con reserva (índice)")

    # ---------------- slot de seguridad: autoguardados durante la partida ----------------
    st, b = api("u3", "POST", "/mundos", {"name": "Nuevo"})
    wl = b["worldId"]
    running = {"pk": {"S": "USER#u3"}, "sk": {"S": "SERVER"}, "status": {"S": "RUNNING"}, "worldId": {"S": wl}}
    ddb.put_item(TableName="spawncloud", Item=running)
    st, b = api("u3", "POST", "/mundos/{worldId}/copias", {}, {"worldId": wl})
    check(st == 409 and "cada 5 minutos" in b["error"],
          "copia de una partida que aún no se autoguarda -> explica que se guarda cada 5 min")
    r = upload_save("u3", wl, 300, final=False, body=b"autoguardado-1")
    wrec = mc.get_world("u3", wl)
    check(r.get("autoguardado") == 1 and mc.num(wrec, "liveSizeBytes") == 300 and mc.num(wrec, "sizeBytes") == 0
          and not mc.world_object_head("u3", wl),
          "un autoguardado va al slot de seguridad; el mundo principal no se toca")
    check(mc.storage_used("u3") == 300, "el slot de seguridad cuenta en el almacenamiento")
    st, b = api("u3", "POST", "/mundos/{worldId}/copias", {"label": "en vivo"}, {"worldId": wl})
    bk = next(x for x in mc.list_backups("u3", wl) if mc.txt(x, "label") == "en vivo")
    check(st == 200 and s3c.get_object(Bucket="mundos-test", Key=mc.txt(bk, "s3Key"))["Body"].read() == b"autoguardado-1",
          "copia manual de un mundo nunca guardado, con la partida en curso: sale del slot de seguridad")
    upload_save("u3", wl, 310, final=False, body=b"autoguardado-2")
    force_due("u3", wl)
    api("u3", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 5}, {"worldId": wl})
    force_due("u3", wl)
    copias.main({}, None)
    auto = next(x for x in mc.list_backups("u3", wl) if mc.txt(x, "kind") == "auto")
    check(s3c.get_object(Bucket="mundos-test", Key=mc.txt(auto, "s3Key"))["Body"].read() == b"autoguardado-2",
          "la copia automática durante la partida sale del último autoguardado")
    st, b = api("u3", "GET", "/mundos")
    pub = next(x for x in b["worlds"] if x["worldId"] == wl)
    check(pub["liveSavedAt"] and pub["liveSizeGb"] is not None, "la página ve el slot de seguridad")
    r = upload_save("u3", wl, 320, final=True, body=b"final")
    wrec = mc.get_world("u3", wl)
    check(r.get("guardado") == 1 and mc.num(wrec, "liveSizeBytes") == 0 and mc.num(wrec, "sizeBytes") == 320
          and s3c.get_object(Bucket="mundos-test", Key=mc.world_s3_key("u3", wl))["Body"].read() == b"final"
          and not s3c.list_objects_v2(Bucket="mundos-test", Prefix=mc.live_s3_key("u3", wl)).get("KeyCount"),
          "el guardado final reemplaza el mundo principal y borra el slot de seguridad")
    r = upload_save("u3", wl, 330, ts=1, final=False)
    check(r.get("viejo") == 1 and mc.num(mc.get_world("u3", wl), "liveSizeBytes") == 0,
          "un autoguardado que llega tarde (después del final) no revive el slot")

    # Caso límite: mundo nuevo que nunca se ha guardado; las primeras copias (manual y automática)
    # salen del autoguardado y registran su peso real, aunque sea de pocos MB
    st, b = api("u3", "POST", "/mundos", {"name": "Primer guardado"})
    wf = b["worldId"]
    ddb.put_item(TableName="spawncloud", Item={**running, "worldId": {"S": wf}})
    small = b"m" * (3 * MB)
    upload_save("u3", wf, len(small), final=False, body=small)
    st, b = api("u3", "POST", "/mundos/{worldId}/copias", {"label": "primera"}, {"worldId": wf})
    first = next(x for x in mc.list_backups("u3", wf) if mc.txt(x, "label") == "primera")
    check(st == 200 and mc.num(first, "sizeBytes") == 3 * MB and b["sizeGb"] > 0,
          "primera copia manual de un mundo nunca guardado: registra su peso real (3 MB, no 0)")
    api("u3", "PATCH", "/mundos/{worldId}", {"backupIntervalMinutes": 5}, {"worldId": wf})
    force_due("u3", wf)
    copias.main({}, None)
    auto_f = [x for x in mc.list_backups("u3", wf) if mc.txt(x, "kind") == "auto"]
    check(len(auto_f) == 1 and mc.num(auto_f[0], "sizeBytes") == 3 * MB,
          "primera copia automática de un mundo nunca guardado: sale del autoguardado con su peso real")
    st, b = api("u3", "GET", "/mundos")
    pub = next(x for x in b["worlds"] if x["worldId"] == wf)
    check(all(x["sizeGb"] > 0 for x in pub["backups"]) and b["storage"]["usedGb"] > 0,
          "la página recibe tamaños > 0 para copias de pocos MB, y el uso cuenta el slot de seguridad")
    ddb.put_item(TableName="spawncloud", Item=running)
    api("u3", "DELETE", "/mundos/{worldId}", path={"worldId": wf})

    # La instancia murió sin guardado final: el slot queda y se puede recuperar o descartar
    upload_save("u3", wl, 340, final=False, body=b"crash")
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u3"}, "sk": {"S": "SERVER"}},
                    UpdateExpression="SET #s = :s", ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":s": {"S": "STOPPED"}})
    st, b = api("u3", "POST", "/mundos/{worldId}/recuperar", None, {"worldId": wl})
    wrec = mc.get_world("u3", wl)
    safety = [x for x in mc.list_backups("u3", wl) if mc.txt(x, "label") == "Antes de recuperar"]
    check(st == 200 and s3c.get_object(Bucket="mundos-test", Key=mc.world_s3_key("u3", wl))["Body"].read() == b"crash"
          and not mc.num(wrec, "liveSizeBytes") and safety,
          "recuperar: el último autoguardado pasa a ser el mundo, con copia del anterior")
    upload_save("u3", wl, 350, final=False)
    check(api("u3", "DELETE", "/mundos/{worldId}/recuperar", path={"worldId": wl})[0] == 200
          and not mc.num(mc.get_world("u3", wl), "liveSizeBytes"), "descartar el slot de seguridad")
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u3"}, "sk": {"S": "SERVER"}},
                    UpdateExpression="SET #s = :s", ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":s": {"S": "RUNNING"}})
    check(api("u3", "POST", "/mundos/{worldId}/recuperar", None, {"worldId": wl})[0] == 409,
          "no se recupera con el servidor encendido")
    ddb.delete_item(TableName="spawncloud", Key={"pk": {"S": "USER#u3"}, "sk": {"S": "SERVER"}})

    # ---------------- borrar mundo: limpia S3 y el índice ----------------
    api("u1", "DELETE", "/mundos/{worldId}", path={"worldId": w1})
    left = s3c.list_objects_v2(Bucket="mundos-test", Prefix=f"worlds/u1/{w1}/").get("KeyCount", 0)
    check(left == 0 and not mc.list_backups("u1"), "borrar mundo borra su archivo y todas sus copias")

    print(f"\n{passed} pruebas OK")


run()
