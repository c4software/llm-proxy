"""
Chargement de la configuration : UN SEUL fichier TOML (data/config.toml),
source unique de vérité. L'environnement ne porte que deux choses :

  * CONFIG_PATH : où trouver le TOML (défaut « data/config.toml ») ;
  * les SECRETS : toute valeur chaîne du TOML peut contenir «${VAR}»,
    remplacé par la variable d'environnement correspondante. Les clés
    d'API restent ainsi hors du fichier (donc hors du dépôt) tandis que
    la structure, elle, est versionnable.

Au premier démarrage, si data/config.toml n'existe pas, le proxy démarre
SANS configuration (SETUP) : aucun backend, aucune clé, et /ui affiche
la page d'installation, qui génère config.toml, .env et l'override.
Rien n'est écrit : le fichier posé, un redémarrage quitte ce mode.
data/config.example.toml reste la référence documentée de chaque réglage.

Ce module ne connaît ni FastAPI, ni httpx2, ni les autres modules du
proxy : il est importé par tous, il n'importe personne.
"""

import os
import re
import sys
import tomllib

# Où est data/ ? À côté du paquet dans l'image (/app/llm_proxy et
# /app/data, voir proxy/Dockerfile) ; un cran plus haut dans le dépôt, où
# le paquet vit dans proxy/ et data/ à la racine. Le premier des deux qui
# existe : le dossier du déploiement est le même d'où qu'on lance le
# proxy (`cd proxy && uvicorn main:app` comme depuis la racine).
# proxy/ : llm_proxy/core/config.py, trois crans plus haut.
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(ROOT, "data")
if not os.path.isdir(DATA_DIR):
    DATA_DIR = os.path.join(os.path.dirname(ROOT), "data")
CONFIG_PATH = os.environ.get("CONFIG_PATH") or os.path.join(
    DATA_DIR, "config.toml")
EXAMPLE_PATH = os.path.join(DATA_DIR, "config.example.toml")

# «${VAR}» dans n'importe quelle chaîne du TOML.
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


# Les «${VAR}» du TOML sans variable d'environnement (ou vide) : remplacés
# par "" sans bruit au chargement — startup les nomme, une clé de backend
# absente se lisant sinon comme un 401 de l'upstream.
MISSING_VARS: set[str] = set()


def _var(m: re.Match) -> str:
    got = os.environ.get(m.group(1), "")
    if not got:
        MISSING_VARS.add(m.group(1))
    return got


def _expand(value):
    """Substitue ${VAR} récursivement dans tout l'arbre chargé."""
    if isinstance(value, str):
        return _VAR.sub(_var, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def expand(value):
    """Les «${VAR}» d'une valeur (un texte, une table) remplacés par
    l'environnement, comme au chargement du fichier."""
    return _expand(value)


# Premier démarrage : pas de fichier de configuration (voir plus haut).
SETUP = False


# Les tables dont les «${VAR}» ne sont PAS substitués : [prompts] va au
# modèle et à la page, un secret d'environnement n'y entre pas.
LITERAL = ("prompts",)


def _expand_top(raw: dict) -> dict:
    return {k: (v if k in LITERAL else _expand(v)) for k, v in raw.items()}


def loads(text: str) -> dict:
    """Un TOML lu comme le fichier : «${VAR}» substitués (hors LITERAL).
    SystemExit s'il est invalide."""
    try:
        return _expand_top(tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"TOML invalide — {exc}")


def load(path: str = CONFIG_PATH) -> dict:
    global SETUP
    if not os.path.exists(path):
        SETUP = True
        print(f"configuration absente : {path} — premier démarrage, la page "
              f"/ui génère la configuration à poser là, puis redémarrer",
              file=sys.stderr)
        return {}
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{path} : TOML invalide — {exc}")
    except OSError as exc:
        raise SystemExit(f"{path} : illisible — {exc}")
    return _expand_top(raw)


CONFIG: dict = load()

# Chaque réglage LU par le proxy, avec son défaut : rempli par get() à
# mesure que les modules se chargent (leurs réglages sont lus à l'import).
# C'est la liste de ce que le proxy connaît — la page en montre les
# valeurs effectives (config_view.py), défauts compris.
READ: dict[str, object] = {}


def section(name: str) -> dict:
    """Une table de premier niveau, toujours un dict (vide si absente)."""
    value = CONFIG.get(name)
    return value if isinstance(value, dict) else {}


def get(path: str, default=None):
    """Lecture pointée : get(\"stats.database\"). `default` si absent."""
    if READ.get(path) is None:
        READ[path] = default
    node = CONFIG
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return default if node is None else node


def _typed(path, default, cast, label):
    value = get(path, default)
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise SystemExit(f"{CONFIG_PATH} : {path} doit être {label} "
                         f"(reçu {value!r})")


def num(path: str, default: float) -> float:
    return _typed(path, default, float, "un nombre")


def integer(path: str, default: int, minimum: int | None = None,
            maximum: int | None = None) -> int:
    """Un entier ; sous `minimum` ou au-dessus de `maximum` (s'ils sont
    donnés), le démarrage — ou le rechargement à chaud, ou la validation à
    blanc d'un TOML proposé (reload.validate) — est refusé."""
    value = _typed(path, default, int, "un entier")
    if minimum is not None and value < minimum:
        raise SystemExit(f"{CONFIG_PATH} : {path} doit valoir {minimum} au moins (reçu {value})")
    if maximum is not None and value > maximum:
        raise SystemExit(f"{CONFIG_PATH} : {path} doit valoir {maximum} au plus (reçu {value})")
    return value


def text(path: str, default: str = "") -> str:
    value = get(path, default)
    return str(value) if value is not None else default


def flag(path: str, default: bool = False) -> bool:
    return bool(get(path, default))


def strings(path: str, default=()) -> list[str]:
    """Liste de chaînes ; une chaîne unique séparée par des virgules est
    acceptée."""
    READ.setdefault(path, list(default))
    value = get(path)
    if value is None:
        return [str(v) for v in default]
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    raise SystemExit(f"{CONFIG_PATH} : {path} doit être une liste de chaînes")


def resolve(path: str) -> str:
    """Chemin lu dans le TOML. Relatif = relatif au DOSSIER DU FICHIER DE
    CONFIGURATION, pas au dossier courant ni à la racine du projet : ce
    que la config désigne vit à côté d'elle, y compris quand CONFIG_PATH
    la range ailleurs."""
    if os.path.isabs(path):
        return path
    return os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), path)
