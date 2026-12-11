"""Plantilla HTML de los correos de Spawn Cloud (avisos por SES y mensajes de Cognito).

Mismos colores que la página y el login (azul noche). Todo con tablas y estilos en
línea porque los clientes de correo ignoran casi todo el CSS. Las imágenes son los
íconos de la página (SITE_URL/img/icons/*.png); si el cliente las bloquea,
el correo se sigue leyendo bien.

Cognito limita el mensaje a 20,000 caracteres: la plantilla anda por los 6,000.
"""

import html
import os

SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")

BG = "#121f37"
CARD = "#0f1a2b"
BORDER = "#2c3e5c"
TEXT = "#d5dbe5"
MUTED = "#8b98ad"
PRIMARY = "#539fe5"
PRIMARY_DARK = "#2b5d9e"
# Misma fuente retro que la página. Gmail y Outlook ignoran las fuentes web y
# usan Courier New, que sigue viéndose "de terminal"; Apple Mail sí la muestra.
PIXEL_FONT = "'Press Start 2P', 'Courier New', Courier, monospace"
FONT = PIXEL_FONT

# Franja de "terreno" de 16 cuadritos (pasto y tierra) debajo del encabezado
_STRIP = ["#5bb346", "#4ea33c", "#5bb346", "#9be15d", "#5bb346", "#4ea33c", "#5bb346", "#5bb346",
          "#4ea33c", "#9be15d", "#5bb346", "#4ea33c", "#5bb346", "#5bb346", "#9be15d", "#4ea33c"]


def _img(name: str, size: int) -> str:
    if not SITE_URL:
        return ""
    return (f'<img src="{SITE_URL}/img/icons/{name}.png" width="{size}" height="{size}" alt="" '
            f'style="display:block;border:0;">')


def _strip() -> str:
    cells = "".join(f'<td style="background:{c};height:8px;font-size:0;line-height:0;">&nbsp;</td>' for c in _STRIP)
    dirt = "".join(f'<td style="background:{c};height:8px;font-size:0;line-height:0;">&nbsp;</td>'
                   for c in ["#a0682d", "#8a5a26"] * 8)
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
            f"<tr>{cells}</tr><tr>{dirt}</tr></table>")


def render(*, title: str, paragraphs: list[str], icon: str = "logo", code: str | None = None,
           code_label: str = "", button: tuple[str, str] | None = None, preheader: str = "",
           image_cid: str | None = None,
           footer: str = "Recibes este correo porque tienes una cuenta en Spawn Cloud.") -> str:
    """Arma el HTML. `paragraphs` y `title` se escapan; `code` va tal cual
    (Cognito necesita su marcador {####} sin escapar)."""
    esc = html.escape
    body = "".join(
        f'<p style="margin:0 0 14px;font:12px/1.9 {FONT};color:{TEXT};">{esc(p).replace(chr(10), "<br>")}</p>'
        for p in paragraphs)
    code_html = ""
    if code is not None:
        # Estilo "ranura de inventario": fondo hundido con borde claro arriba y oscuro abajo
        code_html = (
            f'<p style="margin:6px 0 8px;font:10px/1.6 {FONT};color:{MUTED};'
            f'letter-spacing:1px;">{esc(code_label)}</p>'
            f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 18px;"><tr>'
            f'<td style="background:#0a1220;border:3px solid {BORDER};border-bottom-color:#060b14;'
            f'border-right-color:#060b14;padding:14px 22px;font:26px/1 {PIXEL_FONT};'
            f'letter-spacing:8px;color:#ffd23f;">{code}</td></tr></table>')
    button_html = ""
    if button:
        text, url = button
        button_html = (
            f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:8px 0 6px;"><tr>'
            f'<td style="background:{PRIMARY};border-bottom:4px solid {PRIMARY_DARK};">'
            f'<a href="{esc(url)}" style="display:inline-block;padding:12px 22px;font:12px/1.4 {FONT};'
            f'color:#0f141a;text-decoration:none;">{esc(text)}</a></td></tr></table>')
    image_html = ""
    if image_cid:
        # Imagen adjunta en el mismo correo (cid:): Gmail no muestra imágenes en base64
        image_html = (
            f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:4px 0 18px;"><tr>'
            f'<td style="background:#ffffff;padding:12px;border:3px solid {BORDER};">'
            f'<img src="cid:{esc(image_cid)}" width="240" height="240" alt="QR de cobro CoDi" '
            f'style="display:block;border:0;"></td></tr></table>')
    pre = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{esc(preheader)}</div>'
           if preheader else "")
    return f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="dark">
<link href="https://fonts.googleapis.com/css2?family=Press+Start+2P&amp;display=swap" rel="stylesheet"><title>{esc(title)}</title></head>
<body style="margin:0;padding:0;background:{BG};">{pre}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{BG};">
<tr><td align="center" style="padding:28px 12px;">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;width:100%;">
<tr><td style="padding:0 0 14px;">
  <table role="presentation" cellpadding="0" cellspacing="0"><tr>
    <td style="padding-right:10px;">{_img("logo", 32)}</td>
    <td style="font:14px/1 {PIXEL_FONT};color:#ffffff;letter-spacing:1px;">SPAWN CLOUD</td>
  </tr></table>
</td></tr>
<tr><td style="background:{CARD};border:1px solid {BORDER};">
  {_strip()}
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td style="padding:26px 28px 24px;">
    <table role="presentation" cellpadding="0" cellspacing="0" style="margin-bottom:16px;"><tr>
      <td style="padding-right:14px;vertical-align:middle;">{_img(icon, 54)}</td>
      <td style="vertical-align:middle;font:16px/1.5 {FONT};color:#ffffff;">{esc(title)}</td>
    </tr></table>
    {body}{image_html}{code_html}{button_html}
  </td></tr></table>
</td></tr>
<tr><td style="padding:16px 4px 0;font:9px/1.8 {FONT};color:{MUTED};">
  {esc(footer)}<br>Spawn Cloud no es un producto oficial de Minecraft. No está aprobado por Mojang ni Microsoft
  ni asociado con ellos.
</td></tr>
</table></td></tr></table></body></html>"""


def text_version(title: str, paragraphs: list[str], code: str | None = None, button: tuple[str, str] | None = None) -> str:
    parts = [title, ""] + [p + "\n" for p in paragraphs]
    if code:
        parts.append(f"{code}\n")
    if button:
        parts.append(f"{button[0]}: {button[1]}\n")
    parts.append("— Spawn Cloud")
    return "\n".join(parts)
