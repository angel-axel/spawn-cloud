"""GET /me: quién es el usuario según su token. Prueba rápida de que el login funciona."""

import json


def main(event, context):
    # Claims que dejó el authorizer JWT de API Gateway (payload 2.0)
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    body = {
        "userId": claims["sub"],
        "email": claims.get("email"),
        "mensaje": "Login verificado por API Gateway (JWT de Cognito)",
    }
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
