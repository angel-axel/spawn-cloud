"""Opciones de server.properties que el usuario puede poner en una plantilla.

Solo se aceptan las llaves de SCHEMA, con tipos estrictos; null significa
"usar el default de Minecraft". Lo que maneja la plataforma (puerto, RCON,
carpeta del mundo) va en FORCED_PROPERTIES y no se puede tocar.

Al encender se mandan todas las opciones, no solo las cambiadas: si el
usuario regresa algo al default, el server.properties guardado del mundo
también se corrige.
"""

import re

# Nombres de Minecraft Java
PLAYER_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")

# 1.19 (jun 2022) cambió level-type de "default" a "minecraft:normal"
LEVEL_TYPE_NEW_FORMAT_SINCE = 1654594938
LEVEL_TYPES = {  # opción -> (formato nuevo, formato viejo)
    "normal": ("minecraft:normal", "default"),
    "flat": ("minecraft:flat", "flat"),
    "large_biomes": ("minecraft:large_biomes", "largeBiomes"),
    "amplified": ("minecraft:amplified", "amplified"),
}

# newWorld: solo tiene efecto al generar el mundo. label: nombre corto en el formulario (HELP lo explica)
SCHEMA = {
    "motd": {"type": "text", "max": 59, "default": "Servidor de Spawn Cloud",
             "label": "Mensaje del servidor"},
    "max-players": {"type": "int", "min": 1, "max": 100, "default": 20,
                    "label": "Jugadores máximos"},
    "difficulty": {"type": "choice", "options": ["peaceful", "easy", "normal", "hard"],
                   "default": "easy", "label": "Dificultad"},
    "gamemode": {"type": "choice", "options": ["survival", "creative", "adventure", "spectator"],
                 "default": "survival", "label": "Modo de juego"},
    "force-gamemode": {"type": "bool", "default": False,
                       "label": "Forzar modo de juego"},
    "hardcore": {"type": "bool", "default": False, "newWorld": True, "label": "Extremo"},
    "pvp": {"type": "bool", "default": True, "label": "PvP"},
    "allow-flight": {"type": "bool", "default": False, "label": "Permitir volar"},
    "allow-nether": {"type": "bool", "default": True, "label": "Permitir el Nether"},
    "enable-command-block": {"type": "bool", "default": False, "label": "Bloques de comandos"},
    "spawn-protection": {"type": "int", "min": 0, "max": 64, "default": 16,
                         "label": "Protección del spawn"},
    # Minecraft acepta hasta 32, pero con el heap de los planes no aguanta
    "view-distance": {"type": "int", "min": 3, "max": 16, "default": 10,
                      "label": "Distancia de visión"},
    "simulation-distance": {"type": "int", "min": 3, "max": 16, "default": 10,
                            "label": "Distancia de simulación"},
    "player-idle-timeout": {"type": "int", "min": 0, "max": 120, "default": 0,
                            "label": "Expulsar jugadores inactivos"},
    "online-mode": {"type": "bool", "default": True,
                    "label": "Verificar cuentas"},
    "white-list": {"type": "bool", "default": False, "label": "Activar lista blanca"},
    "enforce-whitelist": {"type": "bool", "default": False,
                          "label": "Expulsar no listados"},
    "generate-structures": {"type": "bool", "default": True, "newWorld": True,
                            "label": "Generar estructuras"},
    "level-seed": {"type": "text", "max": 64, "default": "", "newWorld": True,
                   "label": "Semilla"},
    "level-type": {"type": "choice", "options": list(LEVEL_TYPES), "default": "normal",
                   "newWorld": True, "label": "Tipo de mundo"},
    # Estos dos no van al archivo: la instancia los aplica por RCON (op, whitelist add)
    "ops": {"type": "players", "max": 30, "default": [], "label": "Administradores"},
    "whitelist": {"type": "players", "max": 100, "default": [], "label": "Lista blanca"},
}

# Textos del botón de información (ⓘ) de cada opción en la página
HELP = {
    "motd": "Texto que aparece debajo del nombre del servidor en la lista de Multijugador de Minecraft.",
    "max-players": "Cuántas personas pueden estar conectadas al mismo tiempo. Más jugadores usan más memoria: "
                   "para grupos grandes conviene el plan Medio o Alto.",
    "difficulty": "Qué tan peligrosos son los monstruos y el hambre.",
    "gamemode": "Cómo juega cada persona al entrar por primera vez.",
    "force-gamemode": "Cada jugador entra con el modo de juego de la plantilla, aunque antes lo hayan cambiado "
                      "con comandos.",
    "hardcore": "Dificultad Difícil con una sola vida: si mueres, ya no puedes seguir jugando en ese mundo "
                "(quedas como espectador). Solo se activa al crear un mundo nuevo.",
    "pvp": "Permite que los jugadores se hagan daño entre sí. Si está desactivado, solo los monstruos y el "
           "entorno hacen daño.",
    "allow-flight": "Permite volar en Supervivencia a quien use mods. Si está desactivado, el servidor expulsa a "
                    "quien parezca volar sin permiso. No afecta al modo Creativo.",
    "allow-nether": "Permite viajar al Nether por portales. Si se desactiva, los portales no llevan a ningún lado.",
    "enable-command-block": "Permite que funcionen los bloques de comandos, que solo pueden colocar los "
                            "administradores en Creativo. Útiles para mapas de aventura y minijuegos.",
    "spawn-protection": "Radio en bloques alrededor del punto de aparición donde solo los administradores pueden "
                        "construir o romper. 0 lo desactiva. Solo funciona si hay al menos un administrador.",
    "view-distance": "Cuántos chunks (zonas de 16×16 bloques) se ven alrededor de cada jugador. Más distancia se "
                     "ve mejor, pero usa más memoria y procesador.",
    "simulation-distance": "Hasta cuántos chunks alrededor de cada jugador se mueven los animales, crecen los "
                           "cultivos y funciona la redstone. Valores bajos mejoran el rendimiento.",
    "player-idle-timeout": "Expulsa a quien no se mueva durante estos minutos (0 = nunca). Como el servidor se "
                           "apaga solo cuando no hay nadie conectado, ayuda a no gastar saldo de más.",
    "online-mode": "Verifica con Mojang que cada jugador tenga una cuenta legítima de Minecraft. Si lo "
                   "desactivas, cualquiera puede entrar con cualquier nombre, incluso el de un administrador.",
    "white-list": "Solo pueden entrar los jugadores que estén en la lista blanca.",
    "enforce-whitelist": "Al activar o cambiar la lista blanca, expulsa de inmediato a quien ya esté conectado "
                         "y no aparezca en ella.",
    "generate-structures": "Genera aldeas, templos, fortalezas, barcos hundidos y otras estructuras. "
                           "Solo se aplica al crear un mundo nuevo.",
    "level-seed": "Código que define cómo se genera el mundo: la misma semilla crea el mismo terreno. Vacío = "
                  "aleatoria. Solo se aplica al crear un mundo nuevo.",
    "level-type": "Normal: terreno clásico. Plano: todo plano, ideal para construir. Biomas grandes: biomas "
                  "mucho más extensos. Amplificado: montañas extremas (usa mucha más memoria). Solo al crear "
                  "un mundo nuevo.",
    "ops": "Jugadores con permisos de administrador: pueden usar comandos como /gamemode, /tp o /ban. "
           "Escribe sus nombres de Minecraft, uno por línea.",
    "whitelist": "Nombres de los jugadores que pueden entrar cuando la lista blanca está activada. Uno por línea.",
}

# Ayuda de cada valor posible en las opciones que se eligen con tarjetas
OPTION_HELP = {
    "difficulty": {
        "peaceful": "No aparecen monstruos hostiles, la vida se regenera sola y el hambre no baja.",
        "easy": "Aparecen monstruos, pero hacen poco daño. El hambre no te mata: te deja con 5 corazones.",
        "normal": "La experiencia estándar. Si te quedas sin comida, el hambre te deja con medio corazón.",
        "hard": "Los monstruos hacen más daño, los zombis pueden romper puertas y el hambre puede matarte.",
    },
    "gamemode": {
        "survival": "Consigue recursos, construye y sobrevive: tienes vida y hambre.",
        "creative": "Bloques infinitos, puedes volar y no recibes daño. Ideal para construir.",
        "adventure": "Como Supervivencia, pero no se pueden romper ni colocar bloques libremente. "
                     "Pensado para mapas creados por otros.",
        "spectator": "Vuelas atravesando bloques y solo observas: no interactúas con el mundo.",
    },
}


LIST_KEYS = ("ops", "whitelist")

FORCED_PROPERTIES = {
    "level-name": "world",          # es la carpeta que se respalda en S3
    "server-port": "25565",         # único puerto abierto en el security group
    "enable-query": "false",
}


class SettingsError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _clean_text(value: str) -> str | None:
    # Un salto de línea permitiría inyectar otra propiedad en el archivo
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    return value.strip()


def validate(settings) -> dict:
    """Devuelve solo lo que no es null. SettingsError trae todos los errores juntos."""
    if not isinstance(settings, dict):
        raise SettingsError(["settings debe ser un objeto JSON"])
    errors, clean = [], {}
    for key, value in settings.items():
        spec = SCHEMA.get(key)
        if spec is None:
            errors.append(f"Opción desconocida: {key}")
            continue
        if value is None:
            continue
        kind = spec["type"]
        if kind == "bool":
            if not isinstance(value, bool):
                errors.append(f"{key} debe ser true o false")
                continue
        elif kind == "int":
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not spec["min"] <= value <= spec["max"]:
                errors.append(f"{key} debe ser un entero de {spec['min']} a {spec['max']}")
                continue
        elif kind == "choice":
            if value not in spec["options"]:
                errors.append(f"{key} debe ser uno de: {', '.join(spec['options'])}")
                continue
        elif kind == "text":
            cleaned = _clean_text(value) if isinstance(value, str) else None
            if cleaned is None or len(cleaned) > spec["max"]:
                errors.append(f"{key} debe ser texto de hasta {spec['max']} caracteres, sin saltos de línea")
                continue
            value = cleaned
        elif kind == "players":
            if not isinstance(value, list) or len(value) > spec["max"]:
                errors.append(f"{key} debe ser una lista de hasta {spec['max']} jugadores")
                continue
            bad = [p for p in value if not isinstance(p, str) or not PLAYER_RE.match(p)]
            if bad:
                errors.append(f"{key}: nombres inválidos ({', '.join(map(str, bad[:5]))}). "
                              "Usa 3 a 16 letras, números o _")
                continue
            # Minecraft no distingue mayúsculas en los nombres
            seen, unique = set(), []
            for p in value:
                if p.lower() not in seen:
                    seen.add(p.lower())
                    unique.append(p)
            value = unique
        clean[key] = value
    if errors:
        raise SettingsError(errors)
    return clean


def effective(settings: dict) -> dict:
    return {key: settings.get(key, spec["default"]) for key, spec in SCHEMA.items()}


def escape_property(value: str) -> str:
    """Escapa para .properties de Java.

    Todo lo no-ASCII va como \\uXXXX porque las versiones viejas del servidor
    leen el archivo en ISO-8859-1.
    """
    out = []
    for i, ch in enumerate(value):
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == " " and i == 0:
            out.append("\\ ")  # Properties.load se come los espacios iniciales
        elif 32 <= code < 127:
            out.append(ch)
        elif code > 0xFFFF:  # fuera del BMP (emojis): par sustituto UTF-16
            code -= 0x10000
            out.append(f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}")
        else:
            out.append(f"\\u{code:04x}")
    return "".join(out)


def render(settings: dict, release_time: int) -> dict:
    """Lo que recibe la instancia: {"properties": {...}, "ops": [...], "whitelist": [...]}."""
    eff = effective(settings)
    props = {}
    for key, spec in SCHEMA.items():
        if key in LIST_KEYS:
            continue
        value = eff[key]
        if key == "level-type":
            new_fmt, old_fmt = LEVEL_TYPES[value]
            value = new_fmt if release_time >= LEVEL_TYPE_NEW_FORMAT_SINCE else old_fmt
        elif spec["type"] == "bool":
            value = "true" if value else "false"
        else:
            value = escape_property(str(value))
        props[key] = value
    props.update(FORCED_PROPERTIES)
    return {"properties": props, "ops": eff["ops"], "whitelist": eff["whitelist"]}


def public_schema() -> list[dict]:
    # La página arma el formulario a partir de esto
    out = []
    for key, spec in SCHEMA.items():
        item = {"key": key, **{k: v for k, v in spec.items()}, "help": HELP.get(key, "")}
        if key in OPTION_HELP:
            item["optionHelp"] = OPTION_HELP[key]
        item.setdefault("newWorld", False)
        out.append(item)
    return out
