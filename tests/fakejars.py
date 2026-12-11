"""Jars de mentira para las pruebas: cada URL de Modrinth sirve un .jar armado en
memoria con su META-INF/mods.toml, y se lee por Range igual que en producción."""
import io
import re
import zipfile

JARS = {}       # url -> bytes (los que una prueba arma a mano)
RANGE_CALLS = []


def make_jar(mod_ids, requires=(), bundled=(), filler=0, data=None):
    """requires: [(modId, side)] obligatorias; bundled: modIds metidos como jar-in-jar;
    data: {ruta: texto} archivos extra (p. ej. data/<ns>/worldgen/structure/x.json)."""
    toml = 'modLoader="javafml"\nloaderVersion="[47,)"\nlicense="MIT"\n'
    for mid in mod_ids:
        toml += f'[[mods]]\nmodId="{mid}"\nversion="1.0"\n'
    owner = mod_ids[0] if mod_ids else "x"
    for mid, side in list(requires) + [("forge", "BOTH"), ("minecraft", "BOTH")]:
        toml += (f'[[dependencies.{owner}]]\nmodId="{mid}"\nmandatory=true\n'
                 f'versionRange="[1,)"\nordering="NONE"\nside="{side}"\n')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if filler:  # para que el jar ocupe varios bloques y se lea por partes
            z.writestr(zipfile.ZipInfo("assets/filler.bin"), bytes(range(256)) * (filler // 256))
        z.writestr("META-INF/mods.toml", toml)
        for b in bundled:
            z.writestr(f"META-INF/jarjar/{b}.jar", make_jar([b]))
        for path, text in (data or {}).items():
            z.writestr(path, text)
    return buf.getvalue()


def _default(url):
    # Sin jar armado a mano: un jar cuyo modId es el id del proyecto en minúsculas, sin dependencias
    pid = re.search(r"/data/([^/]+)/", url).group(1)
    return make_jar([pid.lower()])


def install(modding):
    def fake_range(url, start, end):
        RANGE_CALLS.append((url, start, end))
        data = JARS.get(url) or _default(url)
        return data[start:end + 1], len(data)
    modding._http_range = fake_range
