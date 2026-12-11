"""Versiones de Minecraft Java según el manifest oficial de Mojang.

El manifest se cachea 1 hora en memoria del contenedor. Si Mojang no responde
y ya había una copia, se sigue usando la vieja.
"""

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
CACHE_SECONDS = 3600
TIMEOUT_SECONDS = 5
VALID_FORMAT = re.compile(r"^[0-9A-Za-z._-]{1,32}$")

_cache = {"data": None, "at": 0.0}


class VersionError(Exception):
    """El mensaje se manda tal cual al usuario; status es el código HTTP."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "SpawnCloud/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
        return json.loads(res.read())


def get_manifest() -> dict:
    now = time.time()
    if _cache["data"] is None or now - _cache["at"] > CACHE_SECONDS:
        try:
            _cache["data"] = _fetch_json(MANIFEST_URL)
            _cache["at"] = now
        except (urllib.error.URLError, TimeoutError, ValueError) as err:
            if _cache["data"] is None:
                raise VersionError(
                    "No se pudo consultar la lista de versiones de Minecraft. Intenta en un momento.",
                    status=503,
                ) from err
    return _cache["data"]


def _to_epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def release_id(requested: str | None) -> str:
    """"latest" o un id -> id de una versión oficial, solo con el manifiesto (una petición).

    Para fijar la versión al crear un mundo; resolve_version revisa el server.jar al encender.
    """
    requested = (requested or "latest").strip()
    if not VALID_FORMAT.match(requested):
        raise VersionError("Formato de versión inválido. Ejemplos: 26.3 o 1.21.11")
    manifest = get_manifest()
    version_id = manifest["latest"]["release"] if requested == "latest" else requested
    entry = next((v for v in manifest["versions"] if v["id"] == version_id), None)
    if entry is None:
        raise VersionError(f"La versión {version_id} de Minecraft no existe.")
    if entry.get("type") != "release":
        raise VersionError(f"La versión {version_id} es una versión de prueba. Solo se permiten versiones oficiales.")
    return version_id


def resolve_version(requested: str | None) -> dict:
    """"latest" o un id de release -> {"id", "releaseTime", "javaMajor"}.

    Rechaza snapshots/betas y versiones sin server.jar oficial.
    """
    requested = (requested or "latest").strip()
    if not VALID_FORMAT.match(requested):
        raise VersionError("Formato de versión inválido. Ejemplos: 26.3 o 1.21.11")

    manifest = get_manifest()
    version_id = manifest["latest"]["release"] if requested == "latest" else requested

    entry = next((v for v in manifest["versions"] if v["id"] == version_id), None)
    if entry is None:
        raise VersionError(f"La versión {version_id} de Minecraft no existe.")
    if entry.get("type") != "release":
        raise VersionError(
            f"La versión {version_id} es una versión de prueba ({entry.get('type')}). "
            "Solo se permiten versiones oficiales."
        )

    # El detalle de cada versión trae el server.jar y la versión de Java que pide
    try:
        detail = _fetch_json(entry["url"])
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise VersionError("No se pudo verificar la versión. Intenta en un momento.", 503) from err

    if not (detail.get("downloads") or {}).get("server"):
        raise VersionError(f"La versión {version_id} no tiene servidor oficial de Mojang.")

    return {
        "id": version_id,
        # Se usa para elegir el formato de level-type en server.properties
        "releaseTime": _to_epoch(entry["releaseTime"]),
        "javaMajor": int((detail.get("javaVersion") or {}).get("majorVersion", 21)),
    }


# Las versiones anteriores a 1.2.5 no publican server.jar en el manifiesto de Mojang
OLDEST_WITH_SERVER = "1.2.5"


def recent_releases(limit: int | None = None) -> list[str]:
    """Todas las versiones oficiales con servidor, de la más nueva a la más vieja.

    Para el selector de la página y el autocompletado del bot. Si Mojang falla,
    lista vacía: la página deja solo "Más reciente". resolve_version revisa de
    todos modos el server.jar de la versión elegida.
    """
    try:
        manifest = get_manifest()
    except VersionError:
        return []
    out = []
    for v in manifest["versions"]:
        if v.get("type") != "release":
            continue
        out.append(v["id"])
        if v["id"] == OLDEST_WITH_SERVER:
            break
    return out[:limit] if limit else out
