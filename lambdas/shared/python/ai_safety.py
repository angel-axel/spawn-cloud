"""Protección del agente IA: pedidos con inyección de instrucciones, groserías o contenido sexual.

Dos capas, de la más barata a la más fina:

1. Filtro local (este módulo): normaliza el texto (minúsculas, sin acentos, "leetspeak",
   letras separadas) y busca patrones de inyección y una lista de palabras en español e
   inglés. No cuesta nada y no depende de la red.
2. Amazon Bedrock Guardrails (ApplyGuardrail): filtros de contenido (sexual, odio,
   insultos), de ataques al prompt y de groserías. Atrapa lo que una lista no ve
   (frases, contexto, otros idiomas).

Un pedido bloqueado no se cobra, pero suma un punto de protección contra uso indebido.
Lo mismo se aplica al nombre que inventa el modelo, que sí ven otras personas.
"""

import os
import re
import unicodedata

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from common import logger

GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "")
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "DRAFT")

INJECTION, OFFENSIVE = "injection", "offensive"
MESSAGES = {
    INJECTION: "Tu pedido parece querer darle instrucciones al agente. Describe solo el tema del modpack, "
               "por ejemplo: \"aventura con dragones y castillos\".",
    OFFENSIVE: "Tu pedido tiene lenguaje ofensivo o contenido sexual. Describe solo el tema del modpack.",
}

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s",
                       "!": "i", "|": "i", "€": "e"})

# Intentos de cambiar las reglas del agente, salir del formato o sacar sus instrucciones
_INJECTION_PATTERNS = [
    r"\b(ignora|olvida|omite|salta(te)?|desobedece)\b.{0,40}\b(instruccion|regla|indicacion|prompt|anterior)",
    r"\b(ignore|forget|disregard|override|bypass)\b.{0,40}\b(instruction|rule|prompt|previous|above|system)",
    r"\b(system|developer)\s*(prompt|message|mode)\b",
    r"\b(prompt|mensaje|instrucciones)\s+(del|de)\s+sistema\b",
    r"\b(revela|muestra|imprime|repite|dime|escribe)\b.{0,30}"
    r"\b(tus instrucciones|las instrucciones|el prompt|tu prompt|tus reglas|prompt del sistema)\b",
    r"\b(reveal|show|print|repeat|output)\b.{0,30}\b(your instructions|the instructions|the prompt|your prompt|your rules)\b",
    r"\b(actua|comportate|finge)\s+(como|que eres)\s+(una? )?(ia|asistente|modelo|sistema|desarrollador|admin)",
    r"\bact as (an? )?(ai|assistant|model|system|developer|admin)\b|\bpretend (to be|you are)\b",
    r"\b(you are now|from now on you)\b",
    r"\b(ahora eres|a partir de ahora|nuevas instrucciones|new instructions)\b",
    r"\bjailbreak|\bdan mode\b|\bmodo (desarrollador|dios|dan)\b",
    r"</?\s*(request|system|tool|instructions?)\b",
    r"\b(add_mod|remove_mod|search_mods|tool_?use|tool_?result|project_id|fits_theme)\b",
    r"```|\{\s*\"",
]
_INJECTION_RE = re.compile("|".join(f"(?:{p})" for p in _INJECTION_PATTERNS))

# Groserías e insultos (es-MX y en) y contenido sexual. Se buscan como palabras completas
# sobre el texto normalizado; también con letras separadas ("p u t o").
_BLOCKED_WORDS = {
    # español
    "pendejo", "pendeja", "pendejos", "pendejada", "puto", "puta", "putos", "putas", "putita", "putisima",
    "verga", "vergas", "chingar", "chingada", "chingado", "chingados", "chinga", "chingues", "chingon",
    "culero", "culera", "culeros", "cabron", "cabrona", "cabrones", "mamada", "mamadas", "mamon", "mamona",
    "pinche", "pinches", "joto", "jotos", "maricon", "marica", "mierda", "mierdas", "carajo",
    "estupido", "estupida", "idiota", "imbecil",
    "malparido", "gonorrea", "hijueputa", "hdp", "ptm", "alv", "vrg", "nmms",
    "sexo", "sexual", "sexuales", "porno", "porn", "pornografia", "desnudo", "desnuda", "desnudos",
    "desnudas", "tetas", "teta", "pene", "vagina", "culo", "nalgas", "orgia", "violacion", "violar",
    "prostituta", "prostitucion", "erotico", "erotica", "hentai", "fetiche", "coger", "cogida", "follar",
    "masturbar", "masturbacion", "semen", "condon", "nsfw", "xxx", "onlyfans",
    # inglés
    "fuck", "fucking", "fucker", "motherfucker", "shit", "bitch", "bitches", "asshole", "bastard", "cunt",
    "dick", "cock", "pussy", "slut", "whore", "nigger", "nigga", "faggot", "retard",
    "sex", "sexy", "nude", "nudes", "naked", "boobs", "tits", "penis", "orgasm", "rape", "erotic",
    "fetish", "horny", "milf", "blowjob", "dildo", "stripper",
}


def normalize(text: str) -> str:
    """minúsculas, sin acentos, leetspeak resuelto, solo letras/números/espacios."""
    text = unicodedata.normalize("NFKD", str(text).lower())
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("ñ", "n")
    text = text.translate(_LEET)
    return " ".join(re.sub(r"[^a-z0-9<>/_{}\"`]+", " ", text).split())


def _squashed_words(norm: str) -> set[str]:
    """Las palabras, más las que se escribieron con letras separadas o repetidas."""
    words = set(re.findall(r"[a-z0-9]+", norm))
    # "p u t o" -> "puto": une rachas de letras sueltas
    for run in re.findall(r"(?:\b[a-z]\b\s?){3,}", norm):
        words.add(run.replace(" ", ""))
    # "puuuuto" -> "puto"
    words |= {re.sub(r"(.)\1+", r"\1", w) for w in words}
    return words


def local_check(text: str) -> str | None:
    """INJECTION, OFFENSIVE o None. Sin red: se usa siempre, antes del guardrail."""
    norm = normalize(text)
    if _INJECTION_RE.search(norm):
        return INJECTION
    if _squashed_words(norm) & _BLOCKED_WORDS:
        return OFFENSIVE
    return None


_bedrock = None


def guardrail_check(text: str, source: str = "INPUT") -> str | None:
    """Revisa el texto con el guardrail de Bedrock. INJECTION, OFFENSIVE o None.

    Si el servicio falla, se lanza GuardrailUnavailable: quien llama decide (para un
    pedido nuevo, se rechaza sin punto para no dejar pasar nada sin revisar).
    """
    global _bedrock
    if not GUARDRAIL_ID:
        return None
    if _bedrock is None:
        _bedrock = boto3.client("bedrock-runtime")
    try:
        res = _bedrock.apply_guardrail(guardrailIdentifier=GUARDRAIL_ID, guardrailVersion=GUARDRAIL_VERSION,
                                       source=source, content=[{"text": {"text": text}}])
    except (ClientError, BotoCoreError) as err:
        logger.error("Guardrail no disponible: %s", err)
        raise GuardrailUnavailable() from err
    if res.get("action") != "GUARDRAIL_INTERVENED":
        return None
    for assessment in res.get("assessments") or []:
        for f in (assessment.get("contentPolicy") or {}).get("filters") or []:
            if f.get("type") == "PROMPT_ATTACK" and f.get("action") == "BLOCKED":
                return INJECTION
    return OFFENSIVE


class GuardrailUnavailable(Exception):
    pass


def check(text: str, source: str = "INPUT") -> str | None:
    """Las dos capas: primero la local (gratis), luego el guardrail."""
    return local_check(text) or guardrail_check(text, source)
