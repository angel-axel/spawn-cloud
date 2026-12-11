"""Pruebas de recargas por CoDi con pey.

pey se simula (common.pey_request); DynamoDB y Secrets Manager con moto.

Cubre: validación del monto, creación del cobro, webhook (firma, reintentos,
body en base64), conciliación de cobros pendientes, expiración e historial
paginado.

Uso: python tests/test_recharges.py
"""
import base64
import json
import os
import sys
import time
from datetime import datetime, timezone

import boto3
from moto import mock_aws

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x",
    "TABLE_NAME": "spawncloud", "PEY_SECRET_NAME": "spawncloud/pey",
    "MIN_AMOUNT_MXN": "100", "MAX_AMOUNT_MXN": "1000",
})
LAMBDAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")
for _d in ("shared/python", "recharges", "server", "worlds", "templates", "modpacks"):
    sys.path.insert(0, os.path.join(LAMBDAS, _d))

SECRET = "whsec_" + base64.b64encode(b"super-secret-key-1234567890").decode()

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
            {"AttributeName": "pendingShard", "AttributeType": "S"}, {"AttributeName": "createdAt", "AttributeType": "N"},
        ],
        GlobalSecondaryIndexes=[{
            "IndexName": "PendingIndex",
            "KeySchema": [{"AttributeName": "pendingShard", "KeyType": "HASH"},
                          {"AttributeName": "createdAt", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["userId", "peyRef"]},
        }],
        BillingMode="PAY_PER_REQUEST",
    )
    boto3.client("secretsmanager").create_secret(
        Name="spawncloud/pey", SecretString=json.dumps({"apiKey": "k", "webhookSecret": SECRET}))

    import common
    import recharge_create as crear
    import pey_webhook as webhook
    import recharge_status as estado
    import balance_get as saldo
    import recharge_reconcile as conciliar
    import recharge_history as historial
    from standardwebhooks import Webhook

    def pending_ids():
        res = ddb.query(TableName="spawncloud", IndexName="PendingIndex",
                        KeyConditionExpression="pendingShard = :p",
                        ExpressionAttributeValues={":p": {"S": "PENDING"}})
        return {i["sk"]["S"].removeprefix("RECHARGE#") for i in res["Items"]}

    def set_created(rid, ts, uid="u1"):
        ddb.update_item(TableName="spawncloud", Key={"pk": {"S": f"USER#{uid}"}, "sk": {"S": f"RECHARGE#{rid}"}},
                        UpdateExpression="SET createdAt = :c, qrExpiresAt = :e",
                        ExpressionAttributeValues={":c": {"N": str(ts)}, ":e": {"N": str(ts + 600)}})

    # ---------------- Firma ----------------
    wh = Webhook(SECRET)
    body = '{"a":1}'
    ts = datetime.now(tz=timezone.utc)
    sig = wh.sign("msg_1", ts, body)
    hdrs = {"Webhook-Id": "msg_1", "Webhook-Timestamp": str(int(ts.timestamp())), "Webhook-Signature": sig}
    common.verify_webhook(hdrs, body, SECRET)
    check(True, "firma válida (librería oficial Standard Webhooks) aceptada")
    try:
        common.verify_webhook(hdrs, body + " ", SECRET); check(False, "x")
    except common.InvalidSignature:
        check(True, "firma rechazada: cuerpo alterado")
    old_t = datetime.fromtimestamp(time.time() - 3600, tz=timezone.utc)
    try:
        common.verify_webhook({"webhook-id": "m", "webhook-timestamp": str(int(old_t.timestamp())),
                               "webhook-signature": wh.sign("m", old_t, body)}, body, SECRET); check(False, "x")
    except common.InvalidSignature:
        check(True, "firma rechazada: timestamp de hace 1 hora (reenvío)")

    def user_event(uid, body=None, path=None, qs=None):
        return {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": uid}}}},
                "headers": {"origin": "https://app.test"},
                "body": json.dumps(body) if body is not None else None,
                "pathParameters": path, "queryStringParameters": qs}

    def send_webhook(payload, msg_id):
        raw = json.dumps(payload)
        t = datetime.now(tz=timezone.utc)
        return webhook.main({"body": raw, "headers": {
            "webhook-id": msg_id, "webhook-timestamp": str(int(t.timestamp())),
            "webhook-signature": wh.sign(msg_id, t, raw)}}, None)

    # ---------------- Pey simulado ----------------
    pey_calls = []
    qr_counter = {"n": 0}
    qr_payments = {}  # IDC -> lista de pagos que "tiene" pey
    pn_status, pn_amount = {}, {}  # cobros al celular: transactionId -> estado / monto
    def fake_pey(method, path, payload=None):
        pey_calls.append((method, path, payload))
        if path == "/codi/qr":
            qr_counter["n"] += 1
            idc = f"IDC{qr_counter['n']}"
            qr_payments[idc] = []
            return {"id": idc, "qrString": "QRDATA", "qrImage": "iVBOR"}
        if path.startswith("/transaction/codi/qr/"):
            return {"items": qr_payments.get(path.rsplit("/", 1)[1], [])}
        if path == "/codi/pn":
            if payload["phoneNumber"] == "5500000000":  # número sin CoDi
                raise common.PeyError(400, "phone not enrolled")
            qr_counter["n"] += 1
            tx = f"TXPN{qr_counter['n']}"
            pn_status[tx] = "PENDING"
            return {"transactionId": tx, "codiId": "1" * 20}
        if path.startswith("/transaction/"):
            tx = path.rsplit("/", 1)[1]
            return {"id": tx, "status": pn_status.get(tx, "PENDING"), "amount": pn_amount.get(tx, 0)}
        raise AssertionError(f"llamada inesperada a pey: {path}")
    crear.pey_request = fake_pey
    conciliar.pey_request = fake_pey

    # ---------------- crear.py ----------------
    # El enfriamiento de 15 s se prueba aparte; aquí se crean varias seguidas
    real_cooldown = crear._take_cooldown
    crear._take_cooldown = lambda user_id, now: None
    for amt in [50, 99.99, 1000.01, 2500, 100.123, "abc", "Infinity", "NaN", 1e30]:
        r = crear.main(user_event("u1", {"amount": amt}), None)
        check(r["statusCode"] == 400, f"monto {amt!r} rechazado con 400")
    r = crear.main({**user_event("u1"), "body": "[1,2]"}, None)
    check(r["statusCode"] == 400, "body que no es objeto JSON -> 400")
    check(not pey_calls, "montos inválidos no llaman a pey")

    check(crear.main(user_event("u9", {"amount": 100}), None)["statusCode"] == 201, "monto mínimo $100 aceptado")
    check(crear.main(user_event("u9", {"amount": 1000}), None)["statusCode"] == 201, "monto máximo $1,000 aceptado")
    r = crear.main(user_event("u1", {"amount": 150.5}), None)
    b = json.loads(r["body"])
    rid1 = b["rechargeId"]
    check(r["statusCode"] == 201 and b["qrString"] == "QRDATA" and b["amount"] == 150.5, "recarga QR creada")
    check(common.is_ulid(rid1), f"rechargeId es un ULID ({rid1})")
    item = ddb.get_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": f"RECHARGE#{rid1}"}}).get("Item")
    check(item is not None and item["status"]["S"] == "PENDING", "recarga guardada en USER#u1 / RECHARGE#<ulid>")
    check(pey_calls[-1][1] == "/codi/qr" and pey_calls[-1][2]["metadata"]["rechargeId"] == rid1
          and pey_calls[-1][2]["generateImage"] is True, "pey recibe QR con monto, imagen y metadata")
    check(rid1 in pending_ids(), "recarga nueva aparece en el índice de pendientes")

    # ---------------- webhook.py ----------------
    idc1 = item["peyRef"]["S"]
    paid1 = {"type": "codi.qr.payment_received", "amount": 150.5, "codiQrId": idc1,
             "transactionId": "TX1", "metadata": {}}
    r = send_webhook(paid1, "m1")
    check(json.loads(r["body"])["credited"] is True, "webhook QR acredita")
    check(common.get_balance_cents("u1") == 15050, "saldo = $150.50")
    check(rid1 not in pending_ids(), "recarga pagada sale del índice de pendientes")
    r = send_webhook(paid1, "m1-retry")
    check(json.loads(r["body"])["credited"] is False and common.get_balance_cents("u1") == 15050,
          "webhook repetido NO acredita dos veces")
    r = webhook.main({"body": json.dumps(paid1), "headers": {"webhook-id": "x",
        "webhook-timestamp": str(int(time.time())), "webhook-signature": "v1,AAAA"}}, None)
    check(r["statusCode"] == 401, "webhook con firma falsa -> 401")
    r = send_webhook({"type": "codi.pn.payment_received", "amount": 999, "transactionId": "TXPN-ajeno",
                      "metadata": {}}, "m-pn")
    check(json.loads(r["body"]).get("warning") and common.get_balance_cents("u1") == 15050,
          "webhook de celular de un cobro que no es nuestro -> no acredita")
    # HTTP API puede mandar el body en base64: la firma debe validarse sobre el texto decodificado
    raw = json.dumps({"type": "otro.evento"})
    t_b64 = datetime.now(tz=timezone.utc)
    r = webhook.main({"body": base64.b64encode(raw.encode()).decode(), "isBase64Encoded": True,
                      "headers": {"webhook-id": "m-b64", "webhook-timestamp": str(int(t_b64.timestamp())),
                                  "webhook-signature": wh.sign("m-b64", t_b64, raw)}}, None)
    check(r["statusCode"] == 200 and "ignored" in json.loads(r["body"]), "webhook con body en base64 se valida")

    # ---------------- estado.py (solo DynamoDB) ----------------
    calls_before = len(pey_calls)
    r = estado.main(user_event("u1", path={"id": rid1}), None)
    b = json.loads(r["body"])
    check(b["status"] == "PAID" and b["balance"] == 150.5, "estado: PAID y saldo correcto")
    r = estado.main(user_event("u2", path={"id": rid1}), None)
    check(r["statusCode"] == 404, "otro usuario no puede ver la recarga")
    r = estado.main(user_event("u1", path={"id": "../../USER#u2"}), None)
    check(r["statusCode"] == 404, "ID con formato inválido -> 404")
    r = crear.main(user_event("u1", {"amount": 120}), None)
    rid2 = json.loads(r["body"])["rechargeId"]
    calls_before = len(pey_calls)
    for _ in range(5):
        estado.main(user_event("u1", path={"id": rid2}), None)
    check(len(pey_calls) == calls_before, "estado.py NUNCA llama a pey (polling ligero)")
    check(json.loads(estado.main(user_event("u1", path={"id": rid2}), None)["body"])["status"] == "PENDING",
          "recarga sin pagar -> PENDING")
    check(json.loads(saldo.main(user_event("u1"), None)["body"])["balance"] == 150.5, "GET /saldo = $150.50")

    # ---------------- conciliar.py ----------------
    # rid2 está pendiente pero es recién creada (< 60 s): no se consulta todavía
    calls_before = len(pey_calls)
    res = conciliar.main({}, None)
    check(res == {"pending": 0} and len(pey_calls) == calls_before,
          "conciliador: recarga recién creada se deja al webhook (no llama a pey)")

    # La hacemos "vieja" (2 min) y pey dice que SÍ se pagó, pero el webhook nunca llegó
    set_created(rid2, int(time.time()) - 120)
    idc2 = ddb.get_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": f"RECHARGE#{rid2}"}})["Item"]["peyRef"]["S"]
    qr_payments[idc2] = [{"id": "TX2", "amount": 120, "status": "PAID"}]
    res = conciliar.main({}, None)
    check(res["credited"] == 1 and common.get_balance_cents("u1") == 27050,
          "conciliador acredita pago que el webhook no acreditó")
    check(rid2 not in pending_ids(), "recarga conciliada sale del índice")
    r = send_webhook({"type": "codi.qr.payment_received", "amount": 120, "codiQrId": idc2,
                      "transactionId": "TX2", "metadata": {}}, "m2-late")
    check(json.loads(r["body"])["credited"] is False and common.get_balance_cents("u1") == 27050,
          "webhook tardío tras conciliación NO duplica")

    # Sin pendientes: no llama a pey
    calls_before = len(pey_calls)
    res = conciliar.main({}, None)
    check(res == {"pending": 0} and len(pey_calls) == calls_before,
          "sin pendientes, el conciliador NO llama a pey")

    # Recarga vieja (2 h) sin pagos -> EXPIRED y sale del índice
    r = crear.main(user_event("u1", {"amount": 115}), None)
    rid3 = json.loads(r["body"])["rechargeId"]
    idc3 = ddb.get_item(TableName="spawncloud", Key={"pk": {"S": "USER#u1"}, "sk": {"S": f"RECHARGE#{rid3}"}})["Item"]["peyRef"]["S"]
    set_created(rid3, int(time.time()) - 7200)
    res = conciliar.main({}, None)
    check(res["expired"] == 1 and rid3 not in pending_ids(), "recarga vieja sin pago -> EXPIRED y sale del índice")
    check(json.loads(estado.main(user_event("u1", path={"id": rid3}), None)["body"])["status"] == "EXPIRED",
          "estado muestra EXPIRED")
    r = send_webhook({"type": "codi.qr.payment_received", "amount": 115, "codiQrId": idc3,
                      "transactionId": "TX3", "metadata": {}}, "m3-very-late")
    check(json.loads(r["body"])["credited"] is True and common.get_balance_cents("u1") == 38550,
          "pago muy tardío de recarga EXPIRED se acredita igual (el dinero ya se movió)")
    check(json.loads(estado.main(user_event("u1", path={"id": rid3}), None)["body"])["status"] == "PAID",
          "y la recarga pasa a PAID")

    # Recarga de 2 min sin pagos -> se consulta pero NO se expira todavía
    r = crear.main(user_event("u1", {"amount": 112}), None)
    rid4 = json.loads(r["body"])["rechargeId"]
    set_created(rid4, int(time.time()) - 120)
    res = conciliar.main({}, None)
    check(res["pending"] == 1 and res["expired"] == 0 and rid4 in pending_ids(),
          "recarga dentro de la ventana sigue pendiente")

    # Si pey falla, no se expira
    def pey_down(method, path, payload=None):
        raise common.PeyError(503, "caído")
    conciliar.pey_request = pey_down
    set_created(rid4, int(time.time()) - 7200)
    res = conciliar.main({}, None)
    check(res["errors"] == 1 and res["expired"] == 0 and rid4 in pending_ids(),
          "si pey está caído, no expira (lo reintenta en la próxima ejecución)")

    # ---------------- historial.py ----------------
    conciliar.pey_request = fake_pey
    r = historial.main(user_event("u1"), None)
    b = json.loads(r["body"])
    ids = [i["rechargeId"] for i in b["items"]]
    check(r["statusCode"] == 200 and len(ids) == 4, "historial de u1 trae sus 4 recargas")
    check(ids == sorted(ids, reverse=True) and ids[-1] == rid1, "historial ordenado de la más nueva a la más vieja")
    check({i["status"] for i in b["items"]} <= {"PAID", "PENDING", "EXPIRED"} and b["items"][-1]["status"] == "PAID",
          "historial muestra estados")
    check(all(i["rechargeId"] not in ids for i in json.loads(historial.main(user_event("u9"), None)["body"])["items"]),
          "historial de otro usuario no incluye recargas de u1")
    check(json.loads(historial.main(user_event("nadie"), None)["body"]) == {"items": [], "nextToken": None},
          "usuario sin recargas -> lista vacía")

    # paginación
    p1 = json.loads(historial.main(user_event("u1", qs={"limit": "3"}), None)["body"])
    check(len(p1["items"]) == 3 and p1["nextToken"], "paginación: primera página de 3 con nextToken")
    p2 = json.loads(historial.main(user_event("u1", qs={"limit": "3", "nextToken": p1["nextToken"]}), None)["body"])
    check([i["rechargeId"] for i in p1["items"] + p2["items"]] == ids, "paginación: segunda página continúa sin repetir")
    r = historial.main(user_event("u2", qs={"nextToken": p1["nextToken"]}), None)
    check(r["statusCode"] == 400, "nextToken de otro usuario -> 400")
    r = historial.main(user_event("u1", qs={"nextToken": "basura!!"}), None)
    check(r["statusCode"] == 400, "nextToken inválido -> 400")
    r = historial.main(user_event("u1", qs={"limit": "abc"}), None)
    check(r["statusCode"] == 400, "limit inválido -> 400")

    # ---------------- cobro al celular ----------------
    set_bal = lambda uid: None
    r = crear.main(user_event("u5", {"amount": 150, "method": "phone", "phoneNumber": "55 1234 5678"}), None)
    b = json.loads(r["body"])
    rec = common.get_recharge("u5", b["rechargeId"])
    call = pey_calls[-1]
    check(r["statusCode"] == 201 and b["method"] == "phone" and b["phoneLast4"] == "5678" and "qrImage" not in b
          and call[1] == "/codi/pn" and call[2]["phoneNumber"] == "5512345678" and call[2]["expiration"] >= 360,
          "cobro al celular: POST /codi/pn con el número a 10 dígitos")
    check(rec["method"]["S"] == "phone" and rec["peyRef"]["S"].startswith("TXPN")
          and common.find_recharge_by_ref(rec["peyRef"]["S"])["rechargeId"] == b["rechargeId"],
          "se guarda con el transactionId como referencia (así llega el webhook)")
    tx = rec["peyRef"]["S"]
    r = send_webhook({"type": "codi.pn.payment_received", "amount": 150, "transactionId": tx,
                      "metadata": {"externalMetadata": {"rechargeId": b["rechargeId"], "userId": "u5"}}}, "m-pn2")
    check(json.loads(r["body"])["credited"] is True and common.get_balance_cents("u5") == 15000,
          "webhook codi.pn.payment_received acredita el cobro al celular")
    for bad in ("123", "abcdefghij", "551234567890"):
        r = crear.main(user_event("u5", {"amount": 150, "method": "phone", "phoneNumber": bad}), None)
        check(r["statusCode"] == 400, f"celular inválido {bad!r} -> 400")
    check(crear.main(user_event("u5", {"amount": 150, "method": "fax"}), None)["statusCode"] == 400,
          "método desconocido -> 400")
    r = crear.main(user_event("u5", {"amount": 150, "method": "phone", "phoneNumber": "+52 5512345678"}), None)
    check(r["statusCode"] == 201, "acepta el número con +52")
    r = crear.main(user_event("u5", {"amount": 150, "method": "phone", "phoneNumber": "5587654321"}), None)
    check(r["statusCode"] == 429 and "5678" in json.loads(r["body"])["error"],
          "cambiar de celular el mismo día -> 429 (evita mandar cobros a números ajenos)")
    r = crear.main(user_event("u6", {"amount": 150, "method": "phone", "phoneNumber": "5500000000"}), None)
    check(r["statusCode"] == 502 and "CoDi activado" in json.loads(r["body"])["error"],
          "número sin CoDi -> mensaje claro")
    for i in range(3):
        crear.main(user_event("u5", {"amount": 100, "method": "phone", "phoneNumber": "5512345678"}), None)
    r = crear.main(user_event("u5", {"amount": 100, "method": "phone", "phoneNumber": "5512345678"}), None)
    check(r["statusCode"] == 429 and "máximo" in json.loads(r["body"])["error"],
          f"máximo {crear.MAX_PHONE_CHARGES_PER_DAY} cobros al celular por día")
    # Conciliación del cobro al celular: GET /transaction/{id}
    r = crear.main(user_event("u7", {"amount": 200, "method": "phone", "phoneNumber": "5511112222"}), None)
    rid7 = json.loads(r["body"])["rechargeId"]
    tx7 = common.get_recharge("u7", rid7)["peyRef"]["S"]
    ddb.update_item(TableName="spawncloud", Key=common.recharge_key("u7", rid7),
                    UpdateExpression="SET createdAt = :c", ExpressionAttributeValues={":c": {"N": str(int(time.time()) - 120)}})
    pn_status[tx7], pn_amount[tx7] = "PAID", 200
    conciliar.main({}, None)
    check(common.get_balance_cents("u7") == 20000 and common.get_recharge("u7", rid7)["status"]["S"] == "PAID",
          "la conciliación acredita un cobro al celular cuyo webhook se perdió")

    # ---------------- enfriamiento: doble clic ----------------
    crear._take_cooldown = real_cooldown
    n_before = len([c for c in pey_calls if c[1] == "/codi/qr"])
    codes = [crear.main(user_event("u8", {"amount": 100}), None)["statusCode"] for _ in range(3)]
    n_after = len([c for c in pey_calls if c[1] == "/codi/qr"])
    check(codes == [201, 429, 429] and n_after - n_before == 1,
          "tres clics seguidos en 'Generar QR' -> un solo cobro (los otros 429, sin llamar a pey)")
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u8"}, "sk": {"S": "PROFILE"}},
                    UpdateExpression="SET rechargeLockUntil = :t", ExpressionAttributeValues={":t": {"N": "1"}})
    check(crear.main(user_event("u8", {"amount": 100}), None)["statusCode"] == 201, "pasado el enfriamiento, sí deja")
    real_pey = crear.pey_request
    crear.pey_request = lambda *a, **k: (_ for _ in ()).throw(common.PeyError(503, "caído"))
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u9b"}, "sk": {"S": "PROFILE"}},
                    UpdateExpression="SET balanceCents = :z", ExpressionAttributeValues={":z": {"N": "0"}})
    check(crear.main(user_event("u9b", {"amount": 100}), None)["statusCode"] == 502, "pey caído -> 502")
    crear.pey_request = real_pey
    check(crear.main(user_event("u9b", {"amount": 100}), None)["statusCode"] == 201,
          "si pey falla, el enfriamiento se libera y se puede reintentar de inmediato")

    # ---------------- recargas sin TTL + QR guardado ----------------
    last = common.get_recharge("u9b", json.loads(historial.main(user_event("u9b"), None)["body"])["items"][0]["rechargeId"])
    check("expiresAt" not in last and "qrExpiresAt" in last and last["qrImage"]["S"] == "iVBOR",
          "la recarga ya no usa expiresAt (TTL de la tabla) y guarda el QR para el correo")
    st = json.loads(estado.main(user_event("u9b", path={"id": last["sk"]["S"].removeprefix("RECHARGE#")}), None)["body"])
    check(st["status"] == "PENDING" and st["qrImage"] == "iVBOR" and st["method"] == "qr",
          "si recargas la página, el cobro pendiente regresa con su QR")

    # ---------------- correo con el QR (DynamoDB Streams) ----------------
    import email as email_lib
    import recharge_qr_email as qr_mail
    qr_mail.SES_FROM, qr_mail.SITE_URL = "avisos@spawncloud.test", "https://app.test"
    sent_mail = []
    class FakeSes:
        def send_email(self, **kw):
            sent_mail.append(kw)
    qr_mail.ses = FakeSes()
    ddb.update_item(TableName="spawncloud", Key={"pk": {"S": "USER#u9b"}, "sk": {"S": "PROFILE"}},
                    UpdateExpression="SET email = :e", ExpressionAttributeValues={":e": {"S": "angel@ejemplo.com"}})
    png = b"\x89PNG\r\n\x1a\nFAKE"
    def record(method="qr", event_name="INSERT", expires=None, user="u9b"):
        img = {"qrImage": {"S": base64.b64encode(png).decode()}} if method == "qr" else {}
        return {"eventName": event_name, "dynamodb": {"NewImage": {
            "pk": {"S": f"USER#{user}"}, "sk": {"S": "RECHARGE#01TEST"}, "userId": {"S": user},
            "method": {"S": method}, "amountCents": {"N": "15000"},
            "qrExpiresAt": {"N": str(expires or int(time.time()) + 600)}, **img}}}
    out = qr_mail.main({"Records": [record(), record("phone"), record(event_name="MODIFY"),
                                    record(expires=int(time.time()) - 5)]}, None)
    check(out["sent"] == 1 and len(sent_mail) == 1,
          "correo: solo para un cobro nuevo por QR y vigente (no celular, no cambios, no vencidos)")
    msg = email_lib.message_from_bytes(sent_mail[0]["Content"]["Raw"]["Data"])
    parts = list(msg.walk())
    html = next(p for p in parts if p.get_content_type() == "text/html").get_payload(decode=True).decode()
    image = next(p for p in parts if p.get_content_type() == "image/png")
    check(sent_mail[0]["Destination"]["ToAddresses"] == ["angel@ejemplo.com"] and "$150.00MXN" in msg["Subject"]
          and 'src="cid:codi-qr"' in html and image["Content-ID"] == "<codi-qr>"
          and image.get_payload(decode=True) == png,
          "correo: lleva el QR adjunto e incrustado (cid), el monto y va al correo del usuario")

    print(f"\n{passed} pruebas OK")


run()
