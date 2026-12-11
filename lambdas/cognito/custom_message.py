"""Trigger "Custom message" de Cognito: arma los correos de cuenta con la plantilla
de Spawn Cloud. Cognito los envía con la identidad de SES configurada en el User Pool.

Cognito sustituye {####} por el código (y {username} por el usuario en las
invitaciones), así que esos marcadores tienen que aparecer tal cual en el mensaje.
"""

from email_template import SITE_URL, render

# triggerSource -> (asunto, título, ícono, párrafos, etiqueta del código)
MESSAGES = {
    "CustomMessage_SignUp": (
        "Tu código para entrar a Spawn Cloud", "¡Bienvenido a Spawn Cloud!", "logo",
        ["Ya casi: confirma tu correo con este código y tu cuenta queda lista para encender servidores.",
         "El código vence en 24 horas."],
        "Código de verificación"),
    "CustomMessage_ResendCode": (
        "Tu nuevo código de Spawn Cloud", "Aquí está tu nuevo código", "logo",
        ["Pediste un código nuevo para confirmar tu correo. Los anteriores ya no sirven."],
        "Código de verificación"),
    "CustomMessage_ForgotPassword": (
        "Restablece tu contraseña de Spawn Cloud", "Restablece tu contraseña", "lock",
        ["Alguien (ojalá tú) pidió cambiar la contraseña de tu cuenta. Usa este código en la página de inicio de sesión.",
         "Si no fuiste tú, ignora este correo: tu contraseña sigue igual."],
        "Código para restablecer"),
    "CustomMessage_UpdateUserAttribute": (
        "Confirma tu nuevo correo en Spawn Cloud", "Confirma tu nuevo correo", "chat",
        ["Cambiaste el correo de tu cuenta. Confírmalo con este código para recibir los avisos de tus servidores."],
        "Código de verificación"),
    "CustomMessage_VerifyUserAttribute": (
        "Confirma tu correo en Spawn Cloud", "Confirma tu correo", "chat",
        ["Usa este código para confirmar tu correo."],
        "Código de verificación"),
    "CustomMessage_Authentication": (
        "Tu código de acceso a Spawn Cloud", "Tu código de acceso", "lock",
        ["Usa este código para terminar de iniciar sesión. Si no fuiste tú, cambia tu contraseña."],
        "Código de acceso"),
}


def main(event, context):
    source = event.get("triggerSource")
    request = event.get("request") or {}
    code = request.get("codeParameter") or "{####}"

    if source == "CustomMessage_AdminCreateUser":
        user = request.get("usernameParameter") or "{username}"
        subject, title, icon = "Te invitaron a Spawn Cloud", "Te invitaron a Spawn Cloud", "logo"
        paragraphs = [f"Tu usuario es {user}. Entra con esta contraseña temporal; te pediremos cambiarla."]
        label = "Contraseña temporal"
    elif source in MESSAGES:
        subject, title, icon, paragraphs, label = MESSAGES[source]
    else:
        return event  # sin cambios: Cognito usa su mensaje por defecto

    button = ("Ir a Spawn Cloud", SITE_URL) if SITE_URL else None
    event["response"]["emailSubject"] = subject
    event["response"]["emailMessage"] = render(
        title=title, paragraphs=paragraphs, icon=icon, code=code, code_label=label,
        button=button, preheader=paragraphs[0][:120],
        footer="Recibes este correo porque se usó tu dirección en Spawn Cloud.",
    )
    # SMS no se usa, pero Cognito exige el código también aquí si llegara a mandarlo
    event["response"]["smsMessage"] = f"Spawn Cloud: tu código es {code}"
    return event
