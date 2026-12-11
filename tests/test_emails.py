"""Pruebas de los correos: trigger CustomMessage de Cognito y plantilla HTML.

Revisa que los correos de cuenta lleven los marcadores que Cognito reemplaza
({####} y {username}), que un trigger desconocido no se toque, que el texto se
escape, y que el HTML traiga los íconos y el aviso de que no es oficial.

Uso: python tests/test_emails.py
"""
import os
import sys

os.environ.update({"SITE_URL": "https://app.test", "AWS_DEFAULT_REGION": "us-east-1"})
LAMBDAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lambdas")
for _d in ("shared/python", "cognito"):
    sys.path.insert(0, os.path.join(LAMBDAS, _d))

import custom_message  # noqa: E402
import email_template  # noqa: E402

passed = 0
def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1
    print("OK -", msg)


def event(source, **request):
    return {"triggerSource": source, "request": {"codeParameter": "{####}", **request}, "response": {}}


for source in custom_message.MESSAGES:
    out = custom_message.main(event(source), None)["response"]
    msg = out["emailMessage"]
    check("{####}" in msg and len(msg) < 20000 and out["emailSubject"],
          f"{source}: trae el marcador del código y cabe en el límite de Cognito ({len(msg)} caracteres)")

out = custom_message.main(event("CustomMessage_AdminCreateUser", usernameParameter="{username}"), None)["response"]
check("{username}" in out["emailMessage"] and "{####}" in out["emailMessage"], "invitación: usuario y contraseña temporal")
check(custom_message.main(event("CustomMessage_Otro"), None)["response"] == {}, "trigger desconocido: no se toca")

html = email_template.render(title="<b>x</b>", paragraphs=["Hola <script>", "línea 1\nlínea 2"], icon="chest",
                             button=("Ir", "https://app.test"))
check("&lt;b&gt;x&lt;/b&gt;" in html and "&lt;script&gt;" in html, "título y párrafos se escapan")
check("línea 1<br>línea 2" in html, "los saltos de línea se conservan")
check("https://app.test/img/icons/chest.png" in html and "https://app.test/img/icons/logo.png" in html,
      "usa los íconos de la página")
check("no es un producto oficial de Minecraft" in html, "incluye el aviso de que no es oficial de Minecraft")

ses_msg = custom_message.main(event("CustomMessage_ForgotPassword"), None)["response"]["emailMessage"]
check("Restablece tu contraseña" in ses_msg and "lock.png" in ses_msg, "recuperar contraseña con su propio texto e ícono")

print(f"\n{passed} pruebas OK")
