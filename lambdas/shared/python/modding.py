"""Forge y mods de Modrinth.

Forge: la versión se elige al crear el mundo (la recomendada para esa versión de
Minecraft; si no hay, la más reciente) y queda fija, igual que la de Minecraft:
un mundo con mods no se debe abrir con otras versiones. Solo Minecraft 1.17 o
más nuevo, porque desde ahí el instalador de Forge deja el mismo arranque
(run.sh / unix_args.txt).

Mods: se buscan y descargan de Modrinth (https://docs.modrinth.com/api/),
filtrados por Forge y por la versión del mundo. Se descartan los mods que solo
sirven del lado del cliente. Al agregar uno, también se agregan sus dependencias
obligatorias.

Dependencias: las que declara Modrinth no bastan. Muchos autores no las capturan
ahí (Iron's Spells declara cero y necesita playeranimator e irons_lib), así que
también se lee el META-INF/mods.toml del .jar, que es lo que Forge revisa al
arrancar. Solo se descargan los pedazos del zip que hacen falta (Range).
"""

import base64
import io
import tomllib
import json
import os
import re
import time
import zipfile
import urllib.error
import urllib.parse
import urllib.request

MODRINTH = "https://api.modrinth.com/v2"
FORGE_PROMOS = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
# Modrinth exige un User-Agent que identifique a la aplicación
USER_AGENT = f"spawncloud/1.0 ({os.environ.get('SITE_URL') or 'https://github.com/spawncloud'})"
TIMEOUT = 6
MIN_FORGE_MC = (1, 17)
MAX_MODS = 60
MAX_DEPENDENCY_DEPTH = 4
CACHE_SECONDS = 3600

_cache = {}


class ModError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise ModError("No se encontró en Modrinth", 404) from err
        raise ModError("Modrinth no respondió. Intenta en un momento.", 503) from err
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise ModError("No se pudo consultar el catálogo de mods. Intenta en un momento.", 503) from err


def _post(url: str, payload: dict):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return json.loads(res.read())
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise ModError("No se pudo consultar el catálogo de mods. Intenta en un momento.", 503) from err


def _cached(key: str, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[1] < CACHE_SECONDS:
        return hit[0]
    value = fn()
    _cache[key] = (value, time.time())
    return value


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


# --- Forge ------------------------------------------------------------------
def forge_promos() -> dict:
    """{"1.20.1": "47.3.0", ...}: la recomendada de cada versión, o la más reciente."""
    def load():
        promos = _get(FORGE_PROMOS)["promos"]
        out = {}
        for key, forge in promos.items():
            mc, kind = key.rsplit("-", 1)
            if kind == "recommended" or mc not in out:
                out[mc] = forge
        return {mc: f for mc, f in out.items() if _version_tuple(mc) >= MIN_FORGE_MC}
    return _cached("forge", load)


def forge_versions() -> list[str]:
    """Versiones de Minecraft que se pueden usar con Forge, de la más nueva a la más vieja."""
    return sorted(forge_promos(), key=_version_tuple, reverse=True)


def forge_for(mc_version: str) -> str:
    forge = forge_promos().get(mc_version)
    if not forge:
        raise ModError(f"Forge no está disponible para Minecraft {mc_version}. "
                       "Elige otra versión (1.17 o más nueva).")
    return forge


def forge_installer_url(mc_version: str, forge_version: str) -> str:
    full = f"{mc_version}-{forge_version}"
    return f"{FORGE_MAVEN}/{full}/forge-{full}-installer.jar"


# --- Modrinth ---------------------------------------------------------------
def search(query: str, mc_version: str, offset: int = 0) -> list[dict]:
    facets = [["categories:forge"], [f"versions:{mc_version}"], ["project_type:mod"],
              ["server_side:required", "server_side:optional"]]
    params = urllib.parse.urlencode({"query": query[:80], "facets": json.dumps(facets),
                                     "limit": 20, "offset": max(0, offset), "index": "relevance"})
    hits = _get(f"{MODRINTH}/search?{params}").get("hits", [])
    return [{
        "projectId": h["project_id"], "slug": h.get("slug"), "title": h.get("title"),
        "description": h.get("description", "")[:200], "iconUrl": h.get("icon_url") or None,
        "downloads": h.get("downloads", 0), "clientSide": h.get("client_side"),
        # Categorías de Modrinth sin los loaders (forge, fabric…): ayudan al agente IA a ver de qué trata
        "categories": [c for c in h.get("categories", []) if c not in LOADER_CATEGORIES],
    } for h in hits]


LOADER_CATEGORIES = {"forge", "neoforge", "fabric", "quilt", "liteloader", "rift", "modloader"}


def _best_version(project_id: str, mc_version: str, stable_only: bool = False) -> dict:
    params = urllib.parse.urlencode({"loaders": json.dumps(["forge"]),
                                     "game_versions": json.dumps([mc_version])})
    versions = _get(f"{MODRINTH}/project/{urllib.parse.quote(project_id)}/version?{params}")
    if not versions:
        raise ModError(f"Ese mod no tiene versión para Forge y Minecraft {mc_version}.", 409)
    # Ya vienen de la más nueva a la más vieja; se prefiere una estable
    stable = next((v for v in versions if v.get("version_type") == "release"), None)
    if stable_only and not stable:
        raise ModError(f"Ese mod solo tiene versiones beta o alfa para Minecraft {mc_version}.", 409)
    return stable or versions[0]


def _project(project_id: str) -> dict:
    return _get(f"{MODRINTH}/project/{urllib.parse.quote(project_id)}")


def resolve(project_id: str, mc_version: str, installed: dict, stable_only: bool = False) -> list[dict]:
    """El mod y sus dependencias obligatorias que falten, listos para guardar.

    installed: {projectId: mod} de lo que ya tiene el mundo.
    stable_only: solo versiones "release", también para las dependencias (lo usa el agente IA).

    Dependencias: las de Modrinth y las del mods.toml del .jar (ver arriba). Una que
    no exista en Modrinth para esta versión rechaza el mod: sin ella Forge no arranca.

    Rechaza el mod si él o alguna de sus dependencias se declara incompatible con
    algo instalado, o al revés (Modrinth lo marca como dependency_type "incompatible").
    """
    if not re.fullmatch(r"[A-Za-z0-9]{1,64}", project_id or ""):
        raise ModError("projectId inválido")
    out, seen = [], set(installed)
    # (projectId, profundidad, quién lo pidió, solo cliente, el mods.toml lo exige en el servidor)
    pending = [(project_id, 0, None, False, False)]
    while pending:
        pid, depth, parent, client_only, server_needed = pending.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        project = _project(pid)
        if project.get("server_side") == "unsupported":
            if parent is None:
                raise ModError(f"{project.get('title', 'Ese mod')} solo funciona en el cliente "
                               "(en la computadora de cada jugador), no en el servidor.", 409)
            # Va en el modpack de los jugadores, no en el servidor... salvo que el mods.toml de quien
            # lo pidió lo exija en los dos lados: Forge manda sobre lo que diga Modrinth
            client_only = not server_needed
        version = _best_version(project["id"], mc_version, stable_only)
        files = version.get("files") or []
        file = next((f for f in files if f.get("primary")), files[0] if files else None)
        if (not file or not file.get("url", "").startswith("https://cdn.modrinth.com/")
                or not re.fullmatch(r"[0-9a-f]{128}", file.get("hashes", {}).get("sha512", ""))):
            raise ModError(f"No se encontró el archivo de {project.get('title')}.", 409)
        # El nombre se usa como ruta en la instancia: solo caracteres seguros
        name = file["filename"]
        if not re.fullmatch(r"[A-Za-z0-9._+\-]{1,120}\.jar", name) or name.startswith("."):
            name = f"{project['id']}-{version['id']}.jar"
        deps = version.get("dependencies") or []
        incompatible = sorted({d["project_id"] for d in deps
                               if d.get("dependency_type") == "incompatible" and d.get("project_id")})
        _check_compatible(project, incompatible, installed, out)
        meta = jar_meta(file["url"], file["hashes"]["sha512"])
        entry = {
            "projectId": project["id"], "slug": project.get("slug"), "title": project.get("title"),
            "iconUrl": project.get("icon_url") or None,
            "versionId": version["id"], "versionNumber": version.get("version_number"),
            "fileName": name, "url": file["url"],
            "sha512": file["hashes"]["sha512"], "sha1": file.get("hashes", {}).get("sha1"),
            "size": file.get("size", 0),
            "clientSide": project.get("client_side"),
            "dependencyOf": parent,
            "incompatibleWith": incompatible,
            "modIds": meta["modIds"] + meta["bundled"],  # lo que este jar le da a Forge
        }
        if client_only:
            entry["serverSide"] = "unsupported"
        out.append(entry)
        if depth >= MAX_DEPENDENCY_DEPTH:
            continue
        queued = set()
        for dep in deps:
            if dep.get("dependency_type") != "required":
                continue
            dep_pid = dep.get("project_id") or _project_of_version(dep.get("version_id"))
            if dep_pid and dep_pid not in queued:
                queued.add(dep_pid)
                pending.append((dep_pid, depth + 1, project["id"], client_only, False))
        # Lo que pide el mods.toml y Modrinth no declaró
        provided = set(entry["modIds"])
        for m in list(installed.values()) + out:
            provided.update(m.get("modIds") or [])
        for mod_id, side in meta["requires"]:
            if mod_id in provided:
                continue
            dep_pid = project_for_mod_id(mod_id, mc_version, stable_only)
            if not dep_pid:
                raise ModError(f"{project.get('title', 'Ese mod')} necesita «{mod_id}», que no está en Modrinth "
                               f"para Forge y Minecraft {mc_version}.", 409)
            if dep_pid not in queued:
                queued.add(dep_pid)
                pending.append((dep_pid, depth + 1, project["id"], client_only or side == "CLIENT",
                                not client_only and side != "CLIENT"))
    if len(installed) + len(out) > MAX_MODS:
        raise ModError(f"Máximo {MAX_MODS} mods por mundo (contando dependencias).", 409)
    return out


def _project_of_version(version_id: str | None) -> str | None:
    # Algunas dependencias de Modrinth solo traen version_id
    if not version_id or not re.fullmatch(r"[A-Za-z0-9]{1,64}", version_id):
        return None
    try:
        return _cached(f"ver:{version_id}", lambda: _get(f"{MODRINTH}/version/{version_id}")).get("project_id")
    except ModError:
        return None


# --- Lo que el .jar declara (META-INF/mods.toml) ------------------------------
IGNORED_MOD_IDS = {"forge", "minecraft", "neoforge", "java", "javafml", "lowcodefml"}
JAR_BLOCK = 256 * 1024
MAX_JAR_BYTES = 128 * 1024 * 1024


def _http_range(url: str, start: int, end: int) -> tuple[bytes, int | None]:
    """Bytes [start, end] del archivo y su tamaño total (None si el CDN ignoró el Range
    y mandó el archivo completo)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={start}-{end}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT * 2) as res:
            if res.status == 206:
                total = int(res.headers.get("Content-Range", "/0").rsplit("/", 1)[-1])
                return res.read(), total
            return res.read(MAX_JAR_BYTES + 1), None
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        raise ModError("No se pudo revisar un mod en Modrinth. Intenta en un momento.", 503) from err


class _RemoteFile(io.RawIOBase):
    """Archivo remoto de solo lectura para zipfile: baja bloques con Range según los pide."""

    def __init__(self, url: str):
        self.url, self.pos, self.blocks = url, 0, {}
        data, total = _http_range(url, 0, JAR_BLOCK - 1)
        if total is None:  # sin soporte de Range: ya tenemos todo
            self.full, self.size = data, len(data)
        else:
            self.full, self.size = None, total
            self.blocks[0] = data

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        return self.pos

    def _block(self, n: int) -> bytes:
        if n not in self.blocks:
            start = n * JAR_BLOCK
            self.blocks[n] = _http_range(self.url, start, min(start + JAR_BLOCK, self.size) - 1)[0]
        return self.blocks[n]

    def read(self, n=-1):
        if self.pos >= self.size:
            return b""
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        if self.full is not None:
            chunk = self.full[self.pos:end]
        else:
            parts, p = [], self.pos
            while p < end:
                block = self._block(p // JAR_BLOCK)
                off = p % JAR_BLOCK
                take = block[off:off + (end - p)]
                if not take:
                    break
                parts.append(take)
                p += len(take)
            chunk = b"".join(parts)
        self.pos += len(chunk)
        return chunk

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def _parse_mods_toml(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    """(modIds que trae el jar, [(modId requerido, lado)])."""
    try:
        data = tomllib.loads(text)
        mod_ids = [m.get("modId") for m in data.get("mods", []) if isinstance(m, dict) and m.get("modId")]
        requires = []
        for entries in (data.get("dependencies") or {}).values():
            for d in entries if isinstance(entries, list) else []:
                required = d.get("mandatory") is True or str(d.get("type", "")).lower() == "required"
                if required and d.get("modId"):
                    requires.append((d["modId"], str(d.get("side", "BOTH")).upper()))
        return mod_ids, requires
    except (tomllib.TOMLDecodeError, AttributeError, TypeError):
        # Algunos mods.toml no son TOML válido; Forge es más tolerante. Lectura mínima.
        mod_ids = re.findall(r'\[\[mods\]\][^\[]*?modId\s*=\s*"([^"]+)"', text)
        requires = []
        for block in re.split(r"\[\[dependencies\.", text)[1:]:
            mid = re.search(r'modId\s*=\s*"([^"]+)"', block)
            req = re.search(r"mandatory\s*=\s*true", block) or re.search(r'type\s*=\s*"required"', block)
            side = re.search(r'side\s*=\s*"([A-Za-z]+)"', block)
            if mid and req:
                requires.append((mid.group(1), (side.group(1) if side else "BOTH").upper()))
        return mod_ids, requires


def _toml_of(z: zipfile.ZipFile) -> str | None:
    for name in ("META-INF/mods.toml", "META-INF/neoforge.mods.toml"):
        try:
            return z.read(name).decode("utf-8", "replace")
        except KeyError:
            continue
    return None


# Datos de generación de mundo cuyo "type" apunta a un registro de OTRO mod: si ese mod
# falta, Minecraft no puede cargar el mundo ("Unbound values in registry") y el servidor
# se queda colgado. Pasa con mods que usan una librería de estructuras sin declararla.
WORLDGEN_TYPED = re.compile(r"^data/([a-z0-9_.\-]+)/worldgen/(structure|configured_feature)/.+\.json$")
MAX_WORLDGEN_FILES = 40


def _worldgen_requires(z: zipfile.ZipFile, own: set[str]) -> list[str]:
    """Namespaces de otros mods que usan los datos de generación del jar (sin condiciones)."""
    found, read = set(), 0
    for name in z.namelist():
        m = WORLDGEN_TYPED.match(name)
        if not m or read >= MAX_WORLDGEN_FILES:
            continue
        read += 1
        try:
            data = json.loads(z.read(name).decode("utf-8", "replace"))
        except (ValueError, KeyError, OSError):
            continue
        # Con condiciones (p. ej. "solo si tal mod está cargado") la dependencia es opcional
        if not isinstance(data, dict) or "forge:conditions" in data or "conditions" in data:
            continue
        typ = data.get("type")
        if isinstance(typ, str) and ":" in typ:
            ns = typ.split(":", 1)[0]
            if ns not in own and ns not in IGNORED_MOD_IDS and ns != m.group(1):
                found.add(ns)
    return sorted(found)


def jar_meta(url: str, sha512: str) -> dict:
    """{"modIds", "requires": [(modId, lado)], "bundled": modIds que trae dentro (jar-in-jar)}."""
    def load():
        try:
            z = zipfile.ZipFile(_RemoteFile(url))
            text = _toml_of(z)
            mod_ids, requires = _parse_mods_toml(text) if text else ([], [])
            bundled = []
            for name in z.namelist():
                # Forge JarJar: librerías dentro del jar, ya cuentan como instaladas
                if name.startswith("META-INF/jarjar/") and name.endswith(".jar"):
                    inner = zipfile.ZipFile(io.BytesIO(z.read(name)))
                    inner_toml = _toml_of(inner)
                    if inner_toml:
                        bundled += _parse_mods_toml(inner_toml)[0]
            requires += [(ns, "BOTH") for ns in _worldgen_requires(z, set(mod_ids) | set(bundled))]
        except (zipfile.BadZipFile, OSError) as err:
            raise ModError("No se pudo revisar un mod en Modrinth. Intenta en un momento.", 503) from err
        own = set(mod_ids) | set(bundled)
        sides = {}
        for m, side in requires:
            # Si un modId se pide de los dos lados y también solo en cliente, gana "los dos lados"
            if m not in IGNORED_MOD_IDS and m not in own and sides.get(m) != "BOTH":
                sides[m] = "BOTH" if side != "CLIENT" else sides.get(m, "CLIENT")
        return {"modIds": mod_ids, "requires": sorted(sides.items()), "bundled": bundled}
    return _cached(f"jar2:{url}:{sha512}", load)


def project_for_mod_id(mod_id: str, mc_version: str, stable_only: bool = False) -> str | None:
    """Proyecto de Modrinth cuyo .jar trae ese modId (se verifica abriendo el jar)."""
    if not re.fullmatch(r"[a-z0-9_.\-]{1,64}", mod_id):
        return None

    def find():
        candidates = []
        for slug in dict.fromkeys([mod_id, mod_id.replace("_", "-"), mod_id.replace("_", "")]):
            try:
                candidates.append(_project(slug)["id"])
            except ModError:
                pass
        facets = [["categories:forge"], [f"versions:{mc_version}"], ["project_type:mod"]]
        params = urllib.parse.urlencode({"query": mod_id.replace("_", " "), "facets": json.dumps(facets),
                                         "limit": 5, "index": "relevance"})
        try:
            candidates += [h["project_id"] for h in _get(f"{MODRINTH}/search?{params}").get("hits", [])]
        except ModError:
            pass
        for pid in dict.fromkeys(candidates):
            try:
                version = _best_version(pid, mc_version, stable_only)
            except ModError:
                continue
            files = version.get("files") or []
            file = next((f for f in files if f.get("primary")), files[0] if files else None)
            sha = (file or {}).get("hashes", {}).get("sha512", "")
            if not file or not file.get("url", "").startswith("https://cdn.modrinth.com/") or not sha:
                continue
            if mod_id in jar_meta(file["url"], sha)["modIds"]:
                return pid
        return None
    return _cached(f"modid:{mc_version}:{int(stable_only)}:{mod_id}", find)


def _check_compatible(project: dict, incompatible: list[str], installed: dict, pending: list[dict]) -> None:
    # En los dos sentidos: lo que el mod nuevo declara y lo que declaran los ya instalados
    current = list(installed.values()) + pending
    for m in current:
        if m["projectId"] in incompatible or project["id"] in (m.get("incompatibleWith") or []):
            raise ModError(f"{project.get('title', 'Ese mod')} no es compatible con {m.get('title')}.", 409)


def manifest(mods: list[dict]) -> list[dict]:
    """Lo que necesita la instancia para descargar y verificar cada mod.
    Las dependencias que solo van del lado del jugador no se instalan en el servidor."""
    return [{"fileName": m["fileName"], "url": m["url"], "sha512": m["sha512"]}
            for m in mods if m.get("serverSide") != "unsupported"]


def client_env(mod: dict) -> str:
    """Si el launcher del jugador baja el mod. Una dependencia va siempre: Forge revisa
    las dependencias obligatorias también en el cliente, aunque Modrinth diga que esa
    librería "no va en el cliente" (SmartBrainLib, por ejemplo)."""
    if mod.get("dependencyOf"):
        return "required"
    side = mod.get("clientSide")
    return side if side in ("required", "optional", "unsupported") else "required"


def without(mods: list[dict], project_id: str) -> list[dict]:
    """Quita un mod de una lista. Una dependencia no sale mientras siga el mod que la pidió."""
    target = next((m for m in mods if m["projectId"] == project_id), None)
    if not target:
        raise ModError("Ese mod no está instalado", 404)
    parent = next((m for m in mods if m["projectId"] == target.get("dependencyOf")), None)
    if parent:
        raise ModError(f"Lo necesita {parent['title']}. Quita ese mod primero.", 409)
    return [m for m in mods if m["projectId"] != project_id]


def public(mods: list[dict]) -> list[dict]:
    # Lo que ve la página de cada mod (sin URLs ni hashes)
    return [{k: m.get(k) for k in ("projectId", "slug", "title", "iconUrl", "versionNumber",
                                   "clientSide", "dependencyOf")} for m in mods]


# --- Descargar como modpack (.mrpack) ---------------------------------------
def _fill_sha1(mods: list[dict]) -> None:
    """El formato .mrpack pide sha1 y sha512. Los mods guardados antes de que se
    guardara el sha1 se completan con una sola consulta a Modrinth (por sha512)."""
    missing = [m for m in mods if not m.get("sha1")]
    if not missing:
        return
    found = _post(f"{MODRINTH}/version_files", {"hashes": [m["sha512"] for m in missing], "algorithm": "sha512"})
    for m in missing:
        version = found.get(m["sha512"]) or {}
        f = next((f for f in version.get("files", []) if f.get("hashes", {}).get("sha512") == m["sha512"]), None)
        if not f:
            raise ModError(f"No se pudo preparar {m.get('title')} para descargar.", 503)
        m["sha1"] = f["hashes"]["sha1"]


def mrpack(name: str, mc_version: str, forge_version: str, mods: list[dict], version_id: str) -> bytes:
    """Archivo .mrpack (formato de modpacks de Modrinth) que importan Modrinth App y
    Prism Launcher: instala Forge y descarga los mods del lado del jugador.
    Solo trae el índice; los mods se bajan de Modrinth (con sus hashes)."""
    mods = [dict(m) for m in mods]
    _fill_sha1(mods)
    index = {
        "formatVersion": 1,
        "game": "minecraft",
        "versionId": version_id,
        "name": name,
        "summary": "Modpack creado en Spawn Cloud",
        "files": [{
            "path": f"mods/{m['fileName']}",
            "hashes": {"sha1": m["sha1"], "sha512": m["sha512"]},
            # Los mods que solo van en el servidor, el launcher del jugador no los baja (y al revés)
            "env": {"client": client_env(m),
                    "server": "unsupported" if m.get("serverSide") == "unsupported" else "required"},
            "downloads": [m["url"]],
            "fileSize": int(m.get("size") or 0),
        } for m in mods],
        "dependencies": {"minecraft": mc_version, "forge": forge_version},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("modrinth.index.json", json.dumps(index, ensure_ascii=False, indent=2))
    return buf.getvalue()


def download_response(name: str, data: bytes) -> dict:
    """Respuesta de API Gateway con el archivo (binario en base64)."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "modpack"
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/x-modrinth-modpack+zip",
                    "Content-Disposition": f'attachment; filename="{safe}.mrpack"'},
        "body": base64.b64encode(data).decode(),
        "isBase64Encoded": True,
    }

