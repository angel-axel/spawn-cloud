"""Vínculo con Discord desde la página (protegido con Cognito).

    GET    /discord          {"linked": bool, "discordName": "..."}
    POST   /discord/codigo   201 {"code": "ABCD-EFGH", "expiresAt": ...} (vence en 10 min)
    DELETE /discord          quita el vínculo
"""

from common import get_user_id, response, route_key
from discord_common import create_code, get_link, unlink


def main(event, context):
    user_id = get_user_id(event)
    route = route_key(event)

    if route == "GET /discord":
        current = get_link(user_id)
        return response(event, 200, {"linked": bool(current),
                                     "discordName": current["discordName"] if current else None})
    if route == "POST /discord/codigo":
        return response(event, 201, create_code(user_id))
    if route == "DELETE /discord":
        unlink(user_id)
        return response(event, 200, {"linked": False})
    return response(event, 404, {"error": "Ruta no encontrada"})
