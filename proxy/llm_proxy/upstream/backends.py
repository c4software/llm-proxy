"""
Les backends : leur déclaration ([backends.<nom>] du TOML), leur client
HTTP, et le ROUTAGE — c'est-à-dire la seule règle qui compte ici, le
PRÉFIXE du modèle désigne le backend. Un backend parle chat/completions
(OpenAI, le défaut) ou Messages (`api = "anthropic"`, voir anthropic.py).

« albert/openweight-large » part vers [backends.albert], « bigchuck/qwen3 »
vers [backends.bigchuck], préfixe retiré avant transfert. Tout modèle doit
être préfixé : sans préfixe reconnu → 400, sans champ model → 400 aussi
(rien à router). Sans table [backends.<nom>], le TOML n'en apporte aucun.

Les BACKENDS DES COMPTES (storage/backends.py) s'y ajoutent, pour le client
de la requête (fairshare.CLIENT) : les siens, puis ceux que d'autres
partagent. Un nom du TOML l'emporte toujours. Les MODÈLES PERMIS du compte
(accounts.MODELS, posés par l'admin) bornent le reste : un modèle hors de
ses motifs n'est ni listé ni routé (403 `model_not_allowed`) ; ses propres backends n'y sont pas soumis. Un
backend PARTAGÉ sert aussi les outils hébergés (served) et compte dans le
partage équitable, comme un backend du TOML ; un backend à soi, non. Un
outil hébergé ne vise qu'un backend partagé par un ADMIN : son nom, pris
par le premier qui le partage, ne doit pas pouvoir capter le trafic des
outils. Les QUOTAS (limiteur, quotas.py) et l'injection de `tool_choice` valent
pour les deux ; seul un admin pose les quotas d'un backend de compte.
"""

import asyncio
import fnmatch
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx2

from ..access import accounts, fairshare
from ..core import config, efforts, limits
from ..core.httputil import backend_headers, error_response, merge_headers
from ..core.settings import META_TIMEOUT, TIMEOUT, TOOL_CHOICE, log
from ..storage import backends as user_backends
from . import albert, anthropic, mistral, quotas


class Backend:
    """Un backend OpenAI-compatible, identifié par son nom = préfixe de
    routage. Ceux marqués quotas=True passent par le limiteur (quotas.py),
    selon leurs règles `limits` et, pour Albert, les limites du compte ;
    les autres sont illimités mais pas toujours allumés — contactés
    uniquement à la demande, jamais sondés en tâche de fond."""

    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.url = str(cfg.get("url", "") or "").rstrip("/")
        if not self.url:
            raise SystemExit(f"backends.{name} : champ 'url' manquant")
        self.api_key = str(cfg.get("api_key", "") or "")
        # Le protocole du backend : « openai » (chat/completions, le
        # défaut) ou « anthropic » (Messages, traduit par anthropic.py).
        self.api = str(cfg.get("api", "openai") or "openai").strip().lower()
        if self.api not in ("openai", "anthropic"):
            raise SystemExit(f"backends.{name} : api = {self.api!r} inconnu "
                             "(attendu : \"openai\" ou \"anthropic\")")
        self.verify_ssl = bool(cfg.get("verify_ssl", True))
        self.quotas = bool(cfg.get("quotas", False))
        self.timeout = float(cfg.get("timeout", TIMEOUT))
        self.meta_timeout = float(cfg.get("meta_timeout", META_TIMEOUT))
        # Poignée de main TCP seulement — traitée par le noyau, même si
        # le serveur derrière est occupé à générer : 1 s suffit à un
        # backend local, souvent ÉTEINT, pour échouer vite. Plus large
        # vers l'Internet.
        self.connect_timeout = float(cfg.get(
            "connect_timeout", 15.0 if self.quotas or self.api == "anthropic" else 1.0))
        # Injection de `tool_choice` : DÉSACTIVÉE PAR DÉFAUT. Le
        # correctif ne vaut que pour les backends dont le schéma a
        # "none" pour défaut (Albert) ; ailleurs il peut nuire :
        #   absent / false → aucune injection (défaut) ;
        #   true           → valeur globale proxy.tool_choice ;
        #   "auto", "required"… → cette valeur-là, pour ce backend.
        self.tool_choice = self._tool_choice(cfg.get("force_tool_choice"))
        # Plafond de `max_tokens` (0 = aucun) : certains clients en
        # demandent plus que le backend n'accepte. La valeur du client est
        # ramenée au plafond, jamais augmentée.
        self.max_tokens = int(cfg.get("max_tokens", 0) or 0)
        # Le backend accepte les images (`image_url`) — pour les modèles
        # que son catalogue déclare multimodaux ; un modèle texte seul y
        # reçoit un texte de remplacement. false = jamais d'image.
        # Anthropic : tous ses modèles de conversation lisent les images
        # (le catalogue le dit modèle par modèle).
        self.images = bool(cfg.get("images", self.api == "anthropic"))
        # Le partage équitable (fairshare.py) compte-t-il ce backend ?
        # Faux : ses requêtes ne pèsent sur la part de personne et n'y
        # attendent jamais.
        self.fair_share = bool(cfg.get("fair_share", True))
        # Chemin d'un endpoint de tokenisation (llama.cpp : "/tokenize")
        # pour un count_tokens EXACT ; vide = estimation locale.
        self.tokenize_path = str(cfg.get("tokenize_path", "") or "").strip()
        # Serveur à gabarit (llama.cpp, vLLM) : il lit `chat_template_kwargs`
        # (et tolère `store`). Faux : ces champs sont retirés avant l'envoi
        # (relaying.fit_fields), une API stricte (Mistral) les refuse.
        self.chat_template = bool(cfg.get("chat_template", False))
        # Niveau de réflexion demandé → niveau envoyé (core/efforts.py) :
        # ceux que le backend accepte ; vide : tels quels. Et les niveaux
        # que proposent ses modèles, par motif (efforts_of).
        try:
            self.effort_map = efforts.effort_map(cfg.get("effort_map"))
            self.model_efforts = efforts.model_efforts(cfg.get("model_efforts"))
        except ValueError as exc:
            raise SystemExit(f"backends.{name} : {exc}")
        # Chaque backend à quotas a SES limiteurs/routeurs (deux comptes
        # Albert avec des clés différentes ne partagent rien).
        try:
            self.limits = limits.rules(cfg.get("limits"))
            # En-têtes propres, ajoutés à chaque requête vers lui, en dernier ;
            # une valeur vide (un ${VAR} absent du .env) n'est pas envoyée.
            heads = backend_headers(cfg.get("headers"))
            self.headers = {n: v for n, v in heads.items() if v.strip()}
            if empty := sorted(set(heads) - set(self.headers)):
                log.warning("backends.%s : en-tête(s) vide(s), non envoyé(s) : %s",
                            name, ", ".join(empty))
        except ValueError as exc:
            raise SystemExit(f"backends.{name} : {exc}")
        self.quota_state = quotas.QuotaState(name, self.limits) if self.quotas else None
        self.client: httpx2.AsyncClient | None = None
        # Le backend d'un compte (storage/backends.py) : son client (None :
        # un backend du TOML) et s'il est offert à tous.
        self.owner: str | None = None
        self.shared = False
        # La tâche qui relit ses limites (watch_quotas), avec quotas.
        self.watch: asyncio.Task | None = None
        # Son créateur est admin : les outils hébergés peuvent le viser.
        self.admin = False
        # Sa table, telle que lue du magasin (refresh compare).
        self.cfg: dict | None = None
        # Dernier catalogue vu lors d'un GET /v1/models (informel, healthz).
        self.models: set[str] = set()
        # alias (minuscule) → id (minuscule), du même catalogue : un alias
        # suit son modèle pour `exposes`.
        self.aliases: dict[str, str] = {}
        # id (minuscule) → type normalisé («image-text-to-text»…), rempli
        # avec le catalogue : c'est lui qui dit si UN modèle voit les
        # images — un backend llama.cpp en sert de toutes sortes, et
        # envoyer une image à un modèle texte seul est un 500 assuré.
        self.model_types: dict[str, str] = {}
        # Backend Anthropic : les `capabilities` (réflexion, effort) et la
        # sortie maximale de chaque modèle, lues avec le catalogue.
        self.model_caps: dict[str, dict] = {}
        # id (minuscule) → niveaux de réflexion que son catalogue annonce
        # (catalog._announced_efforts), rempli avec le catalogue.
        self.announced_efforts: dict[str, list[str]] = {}
        self.model_max_out: dict[str, int] = {}
        # Backend OpenAI : les modèles (minuscules) que son chat passe par
        # /v1/responses (upstream/responses.py) — dits par le catalogue, ou
        # appris d'un refus de chat/completions.
        self.responses_models: set[str] = set()
        # Type imposé pour des modèles de CE backend, par motif (jokers
        # shell, casse ignorée) : pour un catalogue qui ne dit pas ce que
        # sont ses modèles (llama-swap) et dont le nom trompe la déduction.
        overrides = cfg.get("model_types")
        self.type_overrides: dict[str, str] = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (overrides.items() if isinstance(overrides, dict) else ())
            if str(k).strip() and str(v).strip()}
        # Les modèles qu'il expose, par motif sans préfixe (jokers shell,
        # casse ignorée) : les autres ne sont ni listés ni routés, pour
        # personne. Vide : tous.
        self.exposed = model_patterns(cfg.get("models"), name)

    def touch(self) -> None:
        """Une requête lui est destinée, y compris par une route exemptée du
        limiteur ou refusée ensuite par ses quotas."""
        if self.quota_state is not None:
            self.quota_state.asked_at = time.monotonic()

    def exposes(self, model: str) -> bool:
        """Le modèle (préfixé par son nom, ou nu) est-il exposé ? Un alias
        du catalogue lu l'est avec son modèle."""
        if not self.exposed:
            return True
        name = model.lower()
        if name.startswith(self.name + "/"):
            name = name[len(self.name) + 1:]
        return any(fnmatch.fnmatchcase(n, p) for n in {name, self.aliases.get(name, name)}
                   for p in self.exposed)

    def efforts_of(self, model: str) -> list[str] | None:
        """Les niveaux de réflexion que propose `model` (sans préfixe) : ceux
        du premier motif de `model_efforts` qui le vise, lui ou le modèle
        dont il est l'alias, sinon ceux que son catalogue annonce ; None :
        non dits."""
        name = model.lower()
        real = self.aliases.get(name, name)
        names = {name, real}
        return next((levels for p, levels in self.model_efforts.items()
                     if any(fnmatch.fnmatchcase(n, p) for n in names)),
                    self.announced_efforts.get(real))

    @staticmethod
    def _tool_choice(value) -> str | None:
        """None = ne rien injecter pour ce backend (le défaut)."""
        if value is None or value is False:
            return None
        if value is True:
            return TOOL_CHOICE
        return str(value)

    def auth_headers(self) -> dict:
        """Ce que le proxy envoie de lui-même au backend : sa clé, ses
        en-têtes propres (qui l'emportent)."""
        if self.api == "anthropic":
            base = anthropic.headers(self.api_key)
        else:
            base = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return merge_headers(base, self.headers)


def model_patterns(value, name: str) -> tuple[str, ...]:
    """Le réglage `models` d'un backend : une liste de motifs (minuscules)."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise SystemExit(f"backends.{name} : `models` attend une liste de motifs")
    return tuple(dict.fromkeys(p.strip().lower() for p in value if p.strip()))


def load_backends() -> dict[str, Backend]:
    """Une table [backends.<nom>] par backend ; <nom> EST le préfixe de
    routage. Aucune : aucun backend du TOML (ceux des comptes restent)."""
    parsed = config.section("backends")
    out: dict[str, Backend] = {}
    for name, cfg in parsed.items():
        key = str(name).strip().strip("/").lower()
        if not key:
            raise SystemExit("[backends] : nom de backend vide")
        out[key] = Backend(key, cfg if isinstance(cfg, dict) else {})
    return out


BACKENDS: dict[str, Backend] = load_backends()

# Les backends des comptes : (client, identifiant) → Backend. Rechargés de
# leur magasin par refresh(), au démarrage, après chaque écriture et chaque
# changement de rôle d'un compte.
ACCOUNTS: dict[tuple[str, str], Backend] = {}
# Une relecture à la fois : sinon la plus ancienne, finie la dernière,
# remettrait un état périmé.
_refreshing = asyncio.Lock()
# Les clients des backends retirés, fermés après le délai d'une requête (ou
# à l'arrêt).
_retired: set[httpx2.AsyncClient] = set()
# Les plafonds appris rangés en base hors de la boucle, un à la fois.
LEARNING = ThreadPoolExecutor(1, thread_name_prefix="limites-apprises")


def visible() -> dict[str, Backend]:
    """Les backends que voit le client de la requête, par nom : ceux du
    TOML, les siens, puis ceux que d'autres partagent (un des siens du même
    nom les masque)."""
    out = dict(BACKENDS)
    if not ACCOUNTS:
        return out
    me = fairshare.CLIENT.get() or ""
    for b in ACCOUNTS.values():
        if b.owner == me:
            out.setdefault(b.name, b)
    for b in ACCOUNTS.values():
        if b.shared:
            out.setdefault(b.name, b)
    return out


def of_account(bid: str, owner: str | None) -> Backend | None:
    """Le backend actif `bid` du compte `owner` (None : de n'importe qui)."""
    return next((b for (o, i), b in ACCOUNTS.items()
                 if i == bid and (owner is None or o == owner)), None)


def served() -> dict[str, Backend]:
    """Les backends de tous, sans compte : ceux du TOML puis les partagés.
    Pour le modèle qu'un outil hébergé tient de la configuration, et pour
    le partage équitable."""
    out = dict(BACKENDS)
    for b in ACCOUNTS.values():
        if b.shared:
            out.setdefault(b.name, b)
    return out


def permitted(b: Backend, model: str) -> bool:
    """Le client de la requête peut-il employer `model` (préfixé) de `b` ?
    Jamais un modèle que `b` n'expose pas ; sinon toujours sur ses propres
    backends, ailleurs selon les modèles permis de son compte."""
    return b.exposes(model) and (
        (b.owner is not None and b.owner == (fairshare.CLIENT.get() or ""))
        or accounts.permitted(model))


def _find(model: str, table: dict[str, Backend]) -> Backend | None:
    m = model.lower()
    return next((b for name, b in table.items() if m.startswith(name + "/")), None)


def route_backend(payload, *, limited: bool = True) -> Backend | None:
    """Discriminant de routage : le préfixe du modèle. «<nom>/…» part
    vers le backend <nom> ; sans champ model, modèle sans préfixe reconnu,
    ou non permis au compte → None (no_route dit lequel). Le préfixe
    «nom/» se retire avant l'envoi. `limited` faux : ceux du TOML et les partagés d'un admin, sans
    les modèles permis du compte — pour le modèle qu'un outil hébergé tient
    de la configuration."""
    model = ""
    if isinstance(payload, dict):
        model = str(payload.get("model", "") or "")
    if not model:
        return None
    table = visible() if limited else {
        n: b for n, b in served().items() if b.owner is None or b.admin}
    b = _find(model, table)
    if b is None or not (permitted(b, model) if limited else b.exposes(model)):
        return None
    return b


def unknown_prefix_message(model: str) -> str:
    """Texte du 400 «modèle sans préfixe» ; la réponse elle-même est
    construite par httputil.error_response, dans le dialecte du client."""
    prefixes = ", ".join(f"«{n}/»" for n in visible())
    log.warning("modèle %r sans préfixe backend reconnu → 400", model)
    return f"modèle «{model}» sans préfixe backend ; préfixes attendus : {prefixes}"


def no_route(dialect: str, model: str):
    """La réponse quand route_backend n'a rien rendu pour `model` : 400
    `model_required` sans modèle, 404 `model_not_found` si son backend ne
    l'expose pas, 403 `model_not_allowed` s'il existe mais que le compte ne
    peut pas l'employer, 400 `unknown_backend_prefix` sinon."""
    if not model:
        return error_response(dialect, 400, "model_required",
                              "champ «model» attendu : «<backend>/<modèle>»")
    b = _find(model, visible())
    if b is not None and not b.exposes(model):
        return error_response(dialect, 404, "model_not_found",
                              f"modèle «{model}» non exposé par le backend «{b.name}»")
    if b is not None:
        log.warning("modèle %r non permis au compte → 403", model)
        return error_response(dialect, 403, "model_not_allowed",
                              f"modèle «{model}» non permis à ce compte")
    return error_response(dialect, 400, "unknown_backend_prefix",
                          unknown_prefix_message(model))


def strip_backend_prefix(payload: dict, b: Backend) -> bytes:
    """Retire «<nom>/» du champ model (l'upstream ne connaît pas le
    préfixe) et ré-encode le corps. ensure_ascii=False : sans lui, chaque
    accent partirait en «\\uXXXX» — corps gonflé sur des prompts français,
    pour un JSON strictement équivalent."""
    payload["model"] = str(payload["model"])[len(b.name) + 1:]
    return json.dumps(payload, ensure_ascii=False).encode()


def backend_offline_message(b: Backend, exc: Exception) -> str:
    log.warning("backend %s (%s) injoignable : %s → 503", b.name, b.url, exc)
    return f"backend «{b.name}» ({b.url}) hors ligne : {exc}"


def open_client(b: Backend) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        base_url=b.url,
        timeout=httpx2.Timeout(b.timeout, connect=b.connect_timeout),
        follow_redirects=False,
        verify=b.verify_ssl,
    )


async def open_clients() -> None:
    """Un client HTTP par backend, ouvert au démarrage de l'application ;
    puis les backends des comptes."""
    for b in BACKENDS.values():
        b.client = open_client(b)


def watch_quotas(b: Backend) -> asyncio.Task:
    """La tâche de fond d'un backend à quotas, du TOML comme d'un compte :
    reprend les plafonds appris des en-têtes lors d'un démarrage précédent
    et range les nouveaux (storage/backends.learned), lit les limites de
    son compte (albert.refresh), puis les relit toutes
    les [quotas].limits_refresh s ; tant qu'elles n'ont jamais pu être lues
    (backend injoignable), toutes les RETRY_UNLOADED s. Un backend sans
    limites de compte (sans clé, /v1/limits → 404 ou 405) n'est plus
    interrogé, même s'il en avait publié avant (les dernières lues restent). Arrêtée
    quand le backend est retiré."""
    owner = b.owner or ""

    def keep(model: str, caps: dict) -> None:
        try:
            user_backends.learn(owner, b.name, model, caps, account=b.owner is not None)
        except Exception:               # rien de perdu : réappris à la réponse suivante
            log.exception("[%s] limites apprises non rangées", b.name)

    def learn(model: str, caps: dict) -> None:   # dans l'ordre : un seul fil
        LEARNING.submit(keep, model, caps)

    async def run():
        try:
            b.quota_state.set_learned(await asyncio.to_thread(
                user_backends.learned, owner, b.name))
        except Exception:               # la base illisible : on réapprend
            log.exception("[%s] limites apprises illisibles", b.name)
        b.quota_state.on_learn = learn
        loaded = False
        while True:
            b.quota_state.account_tried = time.time()
            got = await albert.refresh(b.quota_state, b)
            if got is None:
                b.quota_state.no_account = True
                log.info("[%s] pas de limites de compte (sans clé, ou /v1/limits "
                         "absent) : règles du backend, familles, générique", b.name)
                return
            if got and not loaded:
                log.info("[%s] limites du compte lues", b.name)
            elif not got and not loaded:
                log.info("[%s] limites du compte indisponibles — règles du backend, "
                         "familles, générique en attendant", b.name)
            loaded = loaded or got
            if quotas.LIMITS_REFRESH <= 0:
                return
            await asyncio.sleep(quotas.LIMITS_REFRESH if loaded
                                else min(quotas.LIMITS_REFRESH, quotas.RETRY_UNLOADED))
    b.watch = asyncio.create_task(run())
    return b.watch


# Une relecture des limites du compte demandée par la page, au plus une
# par backend dans ce délai (s) : un bouton ne martèle pas l'amont.
REREAD_SECONDS = 30.0


def _bucket(lim, caps: dict | None = None) -> dict:
    """Un bucket pour la page : ses fenêtres (consommation, plafonds, délai
    avant libération) et les restants qu'annoncent les en-têtes de l'amont ;
    sans limiteur encore créé, les plafonds seuls."""
    if lim is not None:
        snap = lim.snapshot()
        live = time.monotonic() < lim.left_until
        return {"source": snap["limits_source"], "minute": snap["minute"], "day": snap["day"],
                "remaining": dict(lim.left) if live else {}, "used_ago": snap["used_ago"]}
    caps = {k: quotas.with_margin(caps[k]) for k in limits.KINDS if (caps or {}).get(k)}
    window = lambda r, t: {"requests": 0, "tokens": 0, "frees_in": 0.0,
                           "max_requests": caps.get(r) or None, "max_tokens": caps.get(t) or None}
    return {"minute": window("rpm", "tpm"), "day": window("rpd", "tpd")}


def quota_view(b: Backend) -> dict:
    """L'état du limiteur d'un backend à quotas, pour Configuration →
    Quotas : un bucket par routeur du compte (même inutilisé, avec le restant
    annoncé), par règle, puis les familles et génériques en service ; les
    429 reçus de l'amont malgré le limiteur ; le forfait mensuel."""
    st = b.quota_state
    rows = []
    for rid, caps in sorted(st.router_limits.items(),
                            key=lambda kv: st.bucket_display.get(f"router:{kv[0]}", "")):
        key = f"router:{rid}"
        rows.append({"key": key, "name": st.bucket_display.get(key, key), "source": "compte",
                     **_bucket(st.limiters.get(key), caps),
                     "remaining": st.account_left.get(rid, {})})
    for i, rule in enumerate(st.rules):
        key = f"rule:{i}"
        rows.append({"key": key, "name": ", ".join(rule["models"]), "source": "backend",
                     **_bucket(st.limiters.get(key), rule)})
    for key, lim in sorted(st.limiters.items()):
        if not key.startswith(("router:", "rule:")):
            rows.append({"key": key, "name": lim.name, **_bucket(lim)})
    return {"name": b.name, "owner": b.owner,
            "account_read": st.account_read or None, "upstream_429": st.upstream_429,
            # Sans limites de compte : celles des en-têtes, à la première
            # réponse de chaque modèle.
            "from_headers": st.no_account,
            "buckets": rows,
            "budget": st.budget or [], "budget_read": st.budget_read or None}


def quota_backends() -> list[Backend]:
    """Les backends à quotas : ceux du TOML, puis ceux de tous les comptes."""
    return [b for b in (*BACKENDS.values(), *ACCOUNTS.values()) if b.quotas]


async def reread_account(b: Backend) -> None:
    """Relit tout de suite les limites du compte de `b` (bouton de la page),
    au plus un essai par REREAD_SECONDS, réussi ou non ; jamais pour un
    backend sans limites de compte."""
    st = b.quota_state
    if st.no_account or time.time() - st.account_tried < REREAD_SECONDS:
        return
    st.account_tried = time.time()
    if await albert.refresh(st, b) is None:
        st.no_account = True


async def read_for_page(b: Backend, refresh: bool = False) -> None:
    """Le forfait mensuel du compte de `b` (mistral.refresh), lu quand la
    page Quotas s'affiche, comme watch_quotas lit ses limites : une fois
    par [quotas].limits_refresh (0 : une seule fois), toutes les
    RETRY_UNLOADED s au plus tant qu'il n'a jamais pu l'être ; `refresh`
    (bouton) : ses limites aussi (reread_account), une fois par
    REREAD_SECONDS chacun. Jamais pour un backend qui n'en a pas."""
    st = b.quota_state
    if refresh:
        await reread_account(b)
    if st.no_budget:
        return
    age = time.time() - st.budget_tried
    if not st.budget_tried:
        due = True
    elif refresh:
        due = age >= REREAD_SECONDS
    elif quotas.LIMITS_REFRESH <= 0:
        due = False
    elif st.budget is None:
        due = age >= min(quotas.LIMITS_REFRESH, quotas.RETRY_UNLOADED)
    else:
        due = age >= quotas.LIMITS_REFRESH
    if not due:
        return
    st.budget_tried = time.time()
    if await mistral.refresh(st, b) is None:
        st.no_budget = True


def _stop(b: Backend) -> None:
    if b.watch is not None:
        b.watch.cancel()
    if b.quota_state is not None:
        b.quota_state.close()


def _cfg(row: dict) -> dict:
    """La table [backends.<nom>] d'une ligne du magasin."""
    cfg = {"url": row["url"], "api_key": row["api_key"], "api": row["api"],
           "tokenize_path": row["tokenize_path"], "chat_template": row["chat_template"],
           "effort_map": row["effort_map"], "model_efforts": row["model_efforts"],
           "connect_timeout": 15.0,
           "quotas": row["quotas"], "force_tool_choice": row["tool_choice"] or None,
           "limits": row["limits"], "headers": row["headers"], "models": row["models"]}
    if row["images"] is not None:
        cfg["images"] = row["images"]
    return cfg


# Ce qui fait le client et le limiteur : le reste se règle sur place.
_STRUCTURE = ("url", "api_key", "api", "quotas")


def _retune(b: Backend, name: str, cfg: dict) -> None:
    """Les réglages d'une ligne modifiée, sur le backend en place : son
    client, son catalogue et son limiteur (fenêtres en cours) restent."""
    other = Backend(name, {**cfg, "quotas": False})
    b.name, b.cfg = name, cfg
    b.images, b.tokenize_path, b.tool_choice = other.images, other.tokenize_path, other.tool_choice
    b.chat_template, b.effort_map = other.chat_template, other.effort_map
    b.model_efforts = other.model_efforts
    b.exposed = other.exposed
    headers_changed = b.headers != other.headers
    b.limits, b.headers = other.limits, other.headers
    if b.quota_state is not None:
        b.quota_state.name = name
        b.quota_state.set_rules(other.limits)
        if headers_changed:             # de nouveaux identifiants : le forfait se relit
            b.quota_state.no_budget, b.quota_state.budget_tried = False, 0.0


async def refresh(live) -> None:
    """Relit les backends des comptes de leur magasin. `live` : la fonction
    BLOQUANTE qui rend les clients dont les backends servent encore, avec
    «admin ?» (auth.live_owners : un compte bloqué perd les siens, partagés
    compris).
    Un backend dont ni l'adresse, ni la clé, ni le protocole, ni les quotas
    ne changent garde son client, son catalogue et son limiteur ; le client
    d'un backend retiré ou reconstruit se ferme après son délai de requête
    (une réponse en cours finit)."""
    def read():
        if not user_backends.ENABLED:
            return {}, []
        owners = live()
        return owners, [r for r in user_backends.rows() if r["owner"] in owners]
    async with _refreshing:
        owners, rows = await asyncio.to_thread(read)
        fresh: dict[tuple[str, str], Backend] = {}
        for row in rows:
            key = (row["owner"], row["id"])
            b = ACCOUNTS.get(key)
            cfg = _cfg(row)
            if b is not None and all(b.cfg[k] == cfg[k] for k in _STRUCTURE):
                if (b.name, b.cfg) != (row["name"], cfg):
                    try:
                        _retune(b, row["name"], cfg)
                    except SystemExit as exc:    # une ligne abîmée : gardée telle quelle
                        log.warning("backend de compte %s : réglages écartés : %s",
                                    row["name"], exc)
            else:
                try:
                    b = Backend(row["name"], _cfg(row))
                except SystemExit as exc:    # une ligne abîmée : écartée seule
                    log.warning("backend de compte %s écarté : %s", row["name"], exc)
                    continue
                b.owner, b.cfg = row["owner"], cfg
                b.client = open_client(b)
                if b.quotas:
                    watch_quotas(b)
            b.shared = b.fair_share = row["shared"]
            b.admin = owners[row["owner"]]
            fresh[key] = b
        gone = [b for key, b in ACCOUNTS.items() if fresh.get(key) is not b]
        ACCOUNTS.clear()
        ACCOUNTS.update(fresh)
    for b in gone:
        _stop(b)
        _retired.add(b.client)
        asyncio.get_running_loop().call_later(
            b.timeout, lambda c=b.client: asyncio.ensure_future(_close(c)))


async def _close(client: httpx2.AsyncClient) -> None:
    if client in _retired:
        _retired.discard(client)
        await client.aclose()


async def close_clients() -> None:
    for b in [*BACKENDS.values(), *ACCOUNTS.values()]:
        _stop(b)
        if b.client is not None:
            await b.client.aclose()
    for client in list(_retired):
        await _close(client)
