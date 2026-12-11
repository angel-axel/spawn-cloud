"""Manda por correo el QR de un cobro CoDi nuevo (DynamoDB Streams).

El stream de la tabla dispara esta Lambda; el filtro del event source (CDK) solo
deja pasar INSERT de recargas con method = "qr", así que aquí no se lee nada más.
Si el usuario recarga la página o cierra la pestaña, el QR le queda en el correo.

Va aparte de recharge-create a propósito: crear el cobro no espera a SES, y si SES
falla, el cobro sigue siendo válido (el stream reintenta este envío).
"""

import base64
import os
import time
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

import boto3

from common import TABLE_NAME, dynamodb, logger, mxn_cents
from email_template import render, text_version

SES_FROM = os.environ.get("SES_FROM_ADDRESS", "")
SITE_URL = os.environ.get("SITE_URL", "")
CDMX_OFFSET = 6 * 3600  # México no tiene horario de verano desde 2022
ses = boto3.client("sesv2")


def _hour(ts: int) -> str:
    return time.strftime("%H:%M", time.gmtime(ts - CDMX_OFFSET))


def build_message(to: str, amount_cents: int, expires_at: int, qr_png: bytes) -> bytes:
    title = f"Tu QR para recargar {mxn_cents(amount_cents)}"
    paragraphs = [
        f"Escanéalo desde la app de tu banco, en la sección CoDi, antes de las {_hour(expires_at)} "
        "(hora del centro de México). El saldo se acredita solo en segundos.",
        "Si estás leyendo esto en el mismo celular con el que vas a pagar, ábrelo en otra pantalla "
        "o usa el pago con número de celular en la página.",
    ]
    button = ("Ir a Spawn Cloud", SITE_URL) if SITE_URL else None
    msg = MIMEMultipart("related")
    msg["Subject"] = f"Spawn Cloud: QR de pago por {mxn_cents(amount_cents)}"
    msg["From"] = formataddr(("Spawn Cloud", SES_FROM))
    msg["To"] = to
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text_version(title, paragraphs, button=button), "plain", "utf-8"))
    alt.attach(MIMEText(render(title=title, paragraphs=paragraphs, icon="coin", button=button,
                               preheader=paragraphs[0][:120], image_cid="codi-qr"), "html", "utf-8"))
    msg.attach(alt)
    img = MIMEImage(qr_png, "png")
    img.add_header("Content-ID", "<codi-qr>")
    img.add_header("Content-Disposition", "inline", filename="qr-codi.png")
    msg.attach(img)
    return msg.as_bytes()


def _email_of(user_id: str) -> str | None:
    item = dynamodb.get_item(TableName=TABLE_NAME, Key={"pk": {"S": f"USER#{user_id}"}, "sk": {"S": "PROFILE"}},
                             ProjectionExpression="email").get("Item", {})
    return item.get("email", {}).get("S")


def main(event, context):
    sent = 0
    for record in event.get("Records", []):
        new = (record.get("dynamodb") or {}).get("NewImage") or {}
        # El filtro del stream ya lo garantiza; se revisa de nuevo por si cambia la config
        if (record.get("eventName") != "INSERT" or not new.get("sk", {}).get("S", "").startswith("RECHARGE#")
                or new.get("method", {}).get("S") != "qr" or "qrImage" not in new):
            continue
        user_id = new["userId"]["S"]
        expires_at = int(new["qrExpiresAt"]["N"])
        if expires_at <= time.time():
            continue  # el stream se atrasó y el QR ya venció: no tiene caso mandarlo
        to = _email_of(user_id)
        if not to or not SES_FROM:
            logger.warning("Sin correo para mandar el QR a %s", user_id)
            continue
        png = base64.b64decode(new["qrImage"]["S"].split(",", 1)[-1])
        ses.send_email(FromEmailAddress=SES_FROM, Destination={"ToAddresses": [to]},
                       Content={"Raw": {"Data": build_message(to, int(new["amountCents"]["N"]), expires_at, png)}})
        sent += 1
        logger.info("QR de la recarga %s enviado por correo", new["sk"]["S"])
    return {"sent": sent}
