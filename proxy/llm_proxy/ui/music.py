"""
L'onglet MUSIQUE de la page : composer un morceau (style, paroles) par le
modèle de musique d'un backend ([music].model = "<backend>/<modèle>"), le
garder dans la bibliothèque du compte (storage/music.py). Les routes sont
dans ui/music_routes.py ; ici, ce qu'elles mènent.

DISPONIBLE (`available`) quand [music].model est rempli ET que son backend
le liste dans son catalogue (catalog.fetch_models, gardé
[proxy].catalog_ttl). L'onglet (/ui/session, `music` : `offered`) se
montre quand il l'est ; configuré mais pas servi, seulement au compte qui
a déjà des morceaux, pour sa bibliothèque, sans génération possible.

LA DURÉE. La page n'en donne pas : le modèle choisit la longueur du
morceau d'après les paroles (YuE2 : `duration` est un MAXIMUM). Le proxy
envoie toujours [music].max_seconds comme plafond : il borne le temps de
GPU, et la taille du WAV et du MP3 ; sans lui, le modèle prendrait sa
propre longueur maximale.

LE BACKEND. La route est celle de la capacité `audio_generation` de gufo,
expérimentale (ses champs peuvent changer d'une version à l'autre), au
chemin [music].path s'il est réglé :
`POST /v1/audio/music`, un JOB que `Prefer: wait=<s>` fait tenir dans la
réponse au POST. Fini dans le délai : 200 et le WAV ; délai écoulé : 202
et l'objet du job (`id`), dont on demande l'annulation (`DELETE`, avec
`model` dans le corps, pour un relais qui route sur lui ; un refus est
journalisé). Le POST reste ouvert jusqu'à la fin du morceau : un relais
qui change de modèle (llama-swap) attend la fin d'une requête ouverte,
pas celle d'un job.
Le proxy CHOISIT l'identifiant du job (en-tête JOB_HEADER) : le POST encore
ouvert, il lit son avancement (_follow) et l'annule (_cancel_job). Un gufo
qui ignore l'en-tête répond 404 à ces deux demandes : la génération va au
bout sans pourcentage, et une annulation ferme seulement la requête (le job
peut continuer, la génération suivante attend dans la file du backend). De
même au délai du proxy lui-même ([music].timeout, si le backend ne rend pas
son 202 avant). Erreurs : 400 avant
tout calcul (le champ refusé est nommé dans `error.param`), 404 modèle
inconnu, 429 file pleine, 409 job annulé, 500 échec. La graine est
TOUJOURS envoyée (tirée ici si la page n'en donne pas) : sans elle, YuE2
prend toujours la même, et « Régénérer » ne changerait rien.

EN DEUX REQUÊTES : la partition (`plan_only`, en ABC), puis le morceau
qui la joue (`score`). La page montre ainsi l'étape en cours, et la
bibliothèque garde la partition, que la page peut renvoyer modifiée
(`score` de la demande : la première requête est alors sautée).

SANS PAROLES (vides, ou des balises seules), un INSTRUMENTAL : la mélodie
chantée de la partition passe à l'instrument (_plan). Des paroles vides ne
suffisent pas : YuE2 écrit quand même une mélodie chantée.

LES GÉNÉRATIONS (`Job`). Une tâche de fond par génération, détachée de la
requête : la page peut se fermer, le morceau arrive dans la bibliothèque.
Une à la fois par compte (409), et toutes passent l'une après l'autre au
backend (un seul GPU) : au plus [music].queue en file ou en cours (429
au-delà). La page lit l'état de la sienne (en file, en cours depuis…,
terminé, échec et sa raison) et peut l'annuler. L'état reste lisible une
heure après la fin (JOB_TTL), puis est oublié ; le morceau, lui, est en
base.

LE FICHIER. Le WAV (48 kHz stéréo pour YuE2 : 11,5 Mo par minute) est
converti en MP3 à débit fixe (MP3_BITRATE : 1,4 Mo par minute) par
tools/ffmpeg.py, format d'entrée imposé, seul protocole `file`. Sans
ffmpeg, rien n'est demandé au backend : la génération est refusée.
"""

import asyncio
import json
import math
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field

import httpx2

from ..core import config
from ..core.settings import is_exempt, log
from ..storage import files, music as library, owned, stats
from ..tools import ffmpeg
from ..upstream import backends, catalog, quotas
from ..upstream.relaying import CLIENT_CLOSED
from . import music_score

# «<backend>/<modèle>», préfixé comme tout modèle du proxy. Vide : pas
# d'onglet.
MODEL = config.text("music.model", "").strip()
# Le MP3 d'un morceau au plus, et ce qu'il tient à 192 kbit/s (24 000
# octets par seconde) : la borne de [music].max_seconds.
MAX_MP3_BYTES = 90_000_000
MP3_SECONDS = MAX_MP3_BYTES // 24_000
# Durée (s) d'un morceau au plus : le plafond envoyé au modèle, qui
# choisit la longueur d'après les paroles.
MAX_SECONDS = config.integer("music.max_seconds", 180, minimum=1, maximum=MP3_SECONDS)
# Délai (s) de la requête au backend : chargement du modèle, file du
# backend et composition. Le backend tient le POST un peu moins longtemps
# (WAIT_MARGIN), pour rendre son 202 avant que le proxy ne coupe.
TIMEOUT = config.num("music.timeout", 900)
WAIT_MARGIN = 15
# Générations en file ou en cours, tous comptes confondus.
QUEUE = config.integer("music.queue", 4, minimum=1)
# Octets du WAV lu du backend au plus (tenu en mémoire le temps de la
# conversion) ; au-delà, refusé.
MAX_WAV_BYTES = config.integer("music.max_wav_bytes", 200_000_000)
# Le binaire : un nom cherché dans PATH, ou un chemin. Cherché UNE fois, à
# l'import : «» = pas de conversion, donc pas de génération.
FFMPEG = shutil.which(config.text("music.ffmpeg", "ffmpeg").strip() or "ffmpeg") or ""
CONVERT_TIMEOUT = config.num("music.convert_timeout", 120)
MP3_BITRATE = "192k"
MAX_LYRICS_CHARS = 6000
# Une balise de paroles ([Verse]) ; des paroles qui n'ont qu'elles, ou
# rien : un instrumental, dont voici les parties par défaut.
_SECTION = re.compile(r"\[[^\]\n]*\]")
PLAN_SECTIONS = "[Intro]\n\n[Verse]\n\n[Chorus]\n\n[Outro]"
# Le titre que la page envoie, au plus (au-delà : 400) ; il est ensuite
# coupé au mot à la borne de la bibliothèque (title_of).
MAX_TITLE_INPUT = 1000
# La partition (ABC), au plus, que le modèle l'écrive ou que la page la
# renvoie modifiée : celle d'un morceau de six minutes en fait quelques
# milliers.
MAX_SCORE_CHARS = 60_000
JOB_TTL = 3600
# L'en-tête du POST qui choisit l'identifiant du job (24 chiffres hexa),
# ce que gufo met devant, et le temps (s) entre deux lectures du job.
JOB_HEADER = "X-Gufo-Job-ID"
JOB_PREFIX = "audio_"
FOLLOW_EVERY = 2
# Les phases du job (YuE2) → l'étape montrée par la page.
STEPS = {"semantic": "play", "acoustic": "render", "decode": "render"}
PATH = "/v1/audio/music"


def backend_path() -> str:
    """Le chemin demandé au backend : [music].path, à défaut PATH.
    llama-swap ne relaie pas cette route, seul /upstream/<modèle>/…
    l'atteint. Une adresse complète est refusée au démarrage : la requête,
    et la clé du backend, partiraient vers un autre hôte que le sien."""
    path = config.text("music.path", "").strip() or PATH
    if not re.fullmatch(r"(/[A-Za-z0-9._~:%-]+)+", path):
        raise SystemExit(f"{config.CONFIG_PATH} : music.path doit être un chemin "
                         f"« /… », sans hôte ni paramètres (reçu {path!r})")
    return path


BACKEND_PATH = backend_path()
# L'endpoint des lignes de statistiques.
ENDPOINT = "/ui/music/jobs"


class MusicError(Exception):
    """Une demande refusée ou une génération en échec ; le message est
    pour la page. `status` : le code HTTP à rendre."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _route(address: str) -> tuple[backends.Backend, str] | None:
    """(backend, modèle sans préfixe) d'une adresse «<backend>/<modèle>»
    de la configuration ; None si aucun backend joignable ne la porte."""
    if not address:
        return None
    backend = backends.route_backend({"model": address}, limited=False)
    if backend is None or backend.client is None:
        return None
    return backend, address[len(backend.name) + 1:]


async def available() -> bool:
    """[music].model est-il configuré ET listé par son backend ?"""
    routed = _route(MODEL)
    if routed is None:
        return False
    backend, _ = routed
    listed = await catalog.fetch_models(backend)
    return bool(listed) and any(str(m.get("id", "")).lower() == MODEL.lower()
                                for m in listed)


async def offered(owner: str) -> dict | None:
    """L'onglet pour ce compte (/ui/session, `music`) : {"served": True}
    quand le modèle est servi ; configuré mais pas servi, {"served": False}
    si le compte a des morceaux (sa bibliothèque reste lisible) ; None
    sinon (pas d'onglet)."""
    if not MODEL:
        return None
    if await available():
        return {"served": True}
    if await asyncio.to_thread(library.used, owner) > 0:
        return {"served": False}
    return None


def limits() -> dict:
    """Les bornes que la page applique (et que le proxy revérifie)."""
    return {"max_lyrics_chars": MAX_LYRICS_CHARS,
            "max_score_chars": MAX_SCORE_CHARS,
            "max_title_input": MAX_TITLE_INPUT,
            "library_max_bytes": library.MAX_LIBRARY_BYTES}


# ── la demande ─────────────────────────────────────────────────────────

def _text(body: dict, name: str, limit: int | None) -> str:
    """Un champ texte de la demande ; `limit` : sa longueur au plus (None :
    seule la borne du corps de la route, music_routes.MAX_BODY)."""
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise MusicError(f"« {name} » doit être un texte")
    if limit is not None and len(value) > limit:
        raise MusicError(f"« {name} » dépasse {limit} caractères")
    return value.strip()


def _integer(body: dict, name: str, low: int, high: int) -> int | None:
    value = body.get(name)
    if value is None or value == "":
        return None
    # Un JSON peut porter Infinity, NaN ou 1e400 (un flottant infini).
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or (isinstance(value, float) and not math.isfinite(value)) \
            or value != int(value) or not low <= value <= high:
        raise MusicError(f"« {name} » doit être un entier de {low} à {high}")
    return int(value)


def title_of(text: str) -> str:
    """Le titre d'un morceau : la première ligne non vide de `text`, ses
    espaces réduits, coupée au mot à la borne du titre (library.MAX_TITLE),
    une ellipse marquant la coupe."""
    line = next((" ".join(ln.split()) for ln in text.splitlines() if ln.strip()), "")
    if len(line) <= library.MAX_TITLE:
        return line
    cut = line[:library.MAX_TITLE]
    at = cut.rfind(" ")
    # Un mot plus long que la moitié de la borne : coupé dans le mot.
    cut = cut[:at] if at > library.MAX_TITLE // 2 else cut[:-1]
    return cut.rstrip(" ,;:.-") + "…"


def request_of(body) -> dict:
    """La demande de la page, vérifiée : {title, prompt, lyrics, score,
    duration, seed}, `duration` étant toujours le plafond
    [music].max_seconds. Le titre est celui de la page (`title`), à défaut
    le style, coupé au mot (title_of) ; `score` est vide si le modèle doit
    écrire la partition ; la graine est tirée si la page n'en donne pas."""
    if not isinstance(body, dict):
        raise MusicError("corps JSON attendu : {prompt, title?, lyrics?, score?, seed?}")
    # Le style n'a pas de borne à lui : il part tel quel au modèle.
    prompt = _text(body, "prompt", None)
    if not prompt:
        raise MusicError("le style (« prompt ») est requis")
    seed = _integer(body, "seed", 0, 2**31 - 1)
    return {"title": title_of(_text(body, "title", MAX_TITLE_INPUT)) or title_of(prompt),
            "prompt": prompt,
            "lyrics": _text(body, "lyrics", MAX_LYRICS_CHARS),
            "score": _text(body, "score", MAX_SCORE_CHARS),
            "duration": MAX_SECONDS,
            "seed": secrets.randbelow(2**31) if seed is None else seed}


def checked(body) -> dict:
    """Une partition écrite hors du modèle, contrôlée avant de la jouer
    (music_score.check) : {score : au format du modèle, ou null ;
    problems}. `sung` faux : pour un instrumental."""
    if not isinstance(body, dict) or not isinstance(body.get("sung"), bool):
        raise MusicError("corps JSON attendu : {score, sung: true|false}")
    score, problems = music_score.check(_text(body, "score", MAX_SCORE_CHARS), body["sung"])
    return {"score": score, "problems": problems}


# ── le backend ─────────────────────────────────────────────────────────

def _field(body: bytes, *path: str):
    """Une valeur d'un corps JSON du backend (`error.param`, `id`) ; None
    si le corps n'en a pas."""
    try:
        value = json.loads(body)
        for key in path:
            value = value[key]
    except (ValueError, LookupError, TypeError):
        return None
    return value


async def _cancel_job(backend, model: str, job_id) -> None:
    """Demande l'annulation d'un job que la page ou le délai abandonne, au
    mieux : il occupe le GPU pour rien. `model` part dans le corps, pour un
    relais qui route sur lui. Un refus est journalisé, rien de plus."""
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", job_id):
        log.warning("musique : job abandonné sans identifiant lisible, non annulé")
        return
    try:
        r = await backend.client.request(
            "DELETE", f"{BACKEND_PATH}/{job_id}", json={"model": model},
            headers=backend.auth_headers(),
            timeout=httpx2.Timeout(10, connect=backend.connect_timeout))
    except httpx2.HTTPError as exc:
        log.warning("musique : job %s non annulé (%s)", job_id, type(exc).__name__)
        return
    if not 200 <= r.status_code < 300:
        log.warning("musique : job %s non annulé (HTTP %d : %s)", job_id,
                    r.status_code, r.text[:200])


async def _follow(backend, job_id: str, seen) -> None:
    """Lit un job dont le POST est tenu ouvert, jusqu'à être annulée :
    `seen(phase, pourcentage)`. Trois 404 de suite : le backend ne connaît
    pas cet identifiant (_ask), rien de plus à lire."""
    unknown = 0
    while unknown < 3:
        await asyncio.sleep(FOLLOW_EVERY)
        try:    # en attente, comme le POST, tant que le modèle se charge
            r = await backend.client.request(
                "GET", f"{BACKEND_PATH}/{job_id}", headers=backend.auth_headers(),
                timeout=httpx2.Timeout(TIMEOUT, connect=backend.connect_timeout))
        except httpx2.HTTPError:
            return
        if r.status_code == 404:
            unknown += 1
            continue
        if r.status_code != 200:
            return
        unknown = 0
        total, done = _field(r.content, "gufo", "total"), _field(r.content, "progress")
        seen(_field(r.content, "gufo", "phase"),
             int(done) if total and isinstance(done, (int, float)) else None)


async def _ask(backend, model: str, fields: dict, seen=None) -> bytes:
    """Une requête au modèle de musique, tenue jusqu'à la fin de son job →
    le corps de la réponse (le WAV, ou la partition) ; `seen` : son
    avancement (_follow), sauf chez un backend à quotas, où chaque lecture
    compterait. Annulée, elle annule le job AVANT de lâcher le POST : sans
    requête ouverte, llama-swap peut avoir changé de modèle, et le DELETE
    rechargerait celui-ci. MusicError sinon ;
    le corps d'une erreur du backend va au journal, la page n'en a que le
    statut et le champ refusé."""
    started = time.monotonic()
    elapsed = lambda: int(time.monotonic() - started)  # noqa: E731
    backend.touch()
    if backend.quotas and not is_exempt(PATH):
        try:    # une requête, coût 1 : un morceau n'est pas des tokens
            await backend.quota_state.get_limiter({"model": model}).acquire(1)
        except quotas.QuotaWaitTooLong:
            raise MusicError("le modèle de musique a atteint sa limite de débit", 429)
    digits = secrets.token_hex(12)

    async def post() -> tuple[int, bytes]:
        body = bytearray()
        try:
            async with backend.client.stream(
                    "POST", BACKEND_PATH, json={"model": model, **fields},
                    headers={**backend.auth_headers(),
                             JOB_HEADER: digits,
                             "Prefer": f"wait={max(int(TIMEOUT) - WAIT_MARGIN, 1)}"},
                    timeout=httpx2.Timeout(TIMEOUT, connect=backend.connect_timeout)) as r:
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_WAV_BYTES:
                        break
                stop()
                return r.status_code, bytes(body)
        finally:
            stop()

    # Aucune lecture du job après le POST (fini ou en erreur), pour la même raison.
    stop = lambda: [task.cancel() for task in tasks[1:]]  # noqa: E731
    tasks = [asyncio.ensure_future(post())]
    if seen is not None and not backend.quotas:
        tasks.append(asyncio.ensure_future(_follow(backend, JOB_PREFIX + digits, seen)))
    try:
        status, body = await asyncio.shield(tasks[0])
    except asyncio.CancelledError:
        stop()
        if not tasks[0].done():
            await _cancel_job(backend, model, JOB_PREFIX + digits)
        raise
    except httpx2.TimeoutException:
        raise MusicError(f"le modèle de musique n'a pas répondu en {elapsed()} s", 504)
    except httpx2.HTTPError as exc:
        log.warning("musique : backend %s injoignable (%s)", backend.name,
                    type(exc).__name__)
        # Comme les outils hébergés : 502 pour un backend à quotas
        # (distant), 503 pour un backend local éteint.
        raise MusicError("le backend du modèle de musique est injoignable",
                         502 if backend.quotas else 503)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    if status == 202:
        # Le délai écoulé côté backend : le job tourne encore.
        await _cancel_job(backend, model, _field(body, "id"))
        raise MusicError(f"morceau pas prêt après {elapsed()} s : annulation "
                         f"demandée au backend", 504)
    if status >= 400:
        log.warning("musique : %s a répondu %d : %s", backend.name, status,
                    body[:300].decode("utf-8", "replace"))
        if status == 429:
            raise MusicError("le modèle de musique est occupé (file pleine) : "
                             "réessayez plus tard", 429)
        if status == 404:
            raise MusicError("le modèle de musique n'est pas servi par son backend", 503)
        if status == 409:
            raise MusicError("la génération a été annulée par le backend", 409)
        if status in (400, 413, 415, 422):
            param = _field(body, "error", "param")
            named = f" (champ « {param} »)" if isinstance(param, str) \
                and re.fullmatch(r"[a-z_]{1,40}", param) else ""
            raise MusicError(f"demande refusée par le modèle de musique{named}", 400)
        raise MusicError(f"le modèle de musique a échoué (HTTP {status})", 502)
    if len(body) > MAX_WAV_BYTES:
        raise MusicError(f"morceau trop long (plus de {MAX_WAV_BYTES} octets en WAV)", 413)
    return body


async def _plan(backend, model: str, fields: dict, sung: bool) -> str:
    """La partition que le modèle écrit (`plan_only`) ; sans un mot à
    chanter, sa mélodie chantée passe à l'instrument (music_score.py)."""
    plan = await _ask(backend, model, {
        **fields, "lyrics": fields["lyrics"] or PLAN_SECTIONS, "plan_only": True})
    try:
        score = plan.decode()
        if not 0 < len(score.strip()) <= MAX_SCORE_CHARS:
            raise ValueError(f"{len(score)} caractères")
        return score if sung else music_score.instrumental(score)
    except ValueError as exc:       # UnicodeDecodeError comprise
        log.warning("musique : partition illisible (%s)", exc)
        raise MusicError("la partition du modèle de musique est illisible : "
                         "réessayez (une autre graine en donne une autre)", 502)


async def compose(req: dict, step=lambda name, percent=None: None) -> tuple[bytes, str]:
    """La demande au modèle de musique → (les octets du WAV, la partition
    jouée). Deux requêtes : le modèle écrit la partition (sauf si la
    demande en donne une), puis la joue ; `step` reçoit l'étape en cours
    (« plan », « play », « render ») et son pourcentage s'il est connu. Une ligne de statistiques par morceau,
    quelle que soit l'issue."""
    routed = _route(MODEL)
    if routed is None:
        raise MusicError("génération de musique non configurée ([music].model)", 503)
    backend, model = routed
    started = time.monotonic()
    # Le statut de la ligne de statistiques : celui que la génération rend,
    # 499 si elle est annulée.
    status = 500
    try:
        sung = bool(_SECTION.sub("", req["lyrics"]).strip())
        fields = {"prompt": req["prompt"] if sung else
                  f"Instrumental, {req['prompt']}, no vocals, no singing, "
                  f"no choir, no spoken words",
                  "lyrics": req["lyrics"], "seed": req["seed"]}
        score = req["score"]
        if not score:
            step("plan")
            score = await _plan(backend, model, fields, sung)
        if not sung:
            fields["lyrics"] = music_score.sections(score)
        step("play")
        body = await _ask(backend, model, {
            **fields, "score": score, "score_format": "abc",
            "duration": req["duration"], "response_format": "wav"},
            lambda phase, percent: phase in STEPS and step(STEPS[phase], percent))
        if files.sniff_audio(body[:12]) != "audio/wav":
            log.warning("musique : %s n'a pas rendu un WAV (%d octets, début %r)",
                        MODEL, len(body), body[:12])
            raise MusicError("le modèle de musique n'a pas rendu d'audio lisible", 502)
        status = 200
        return body, score
    except MusicError as exc:
        status = exc.status
        raise
    except asyncio.CancelledError:
        status = CLIENT_CLOSED
        raise
    finally:
        try:
            stats.record(MODEL, backend.name, model, ENDPOINT, status,
                         time.monotonic() - started, 0, 0, True, False)
        except Exception:  # les statistiques ne cassent jamais une génération
            log.exception("stats : génération de musique non enregistrée")


def _mp3_args() -> list[str]:
    """Les arguments de la conversion — FIXES : un WAV en `in`, sa
    première piste son en MP3 à débit fixe en `out.mp3`."""
    return [FFMPEG, "-nostdin", "-hide_banner", "-nostats",
            "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-f", "wav", "-i", "in",
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1",
            "-c:a", "libmp3lame", "-b:a", MP3_BITRATE,
            "-fs", str(MAX_MP3_BYTES), "-f", "mp3", "out.mp3"]


async def to_mp3(wav: bytes) -> bytes:
    """Le WAV du backend en MP3 (tools/ffmpeg.py)."""
    if not FFMPEG:
        raise MusicError("conversion audio indisponible sur ce proxy (ffmpeg absent)", 503)
    try:
        code, mp3, said = await ffmpeg.run(_mp3_args(), wav, MAX_MP3_BYTES, CONVERT_TIMEOUT)
    except asyncio.TimeoutError:
        raise MusicError(f"conversion en MP3 plus longue que {int(CONVERT_TIMEOUT)} s", 504)
    except OSError as exc:      # ffmpeg disparu, disque plein
        log.warning("musique : conversion impossible (%s)", exc)
        raise MusicError("conversion audio impossible sur ce proxy", 503)
    if code != 0 or files.sniff_audio(mp3[:12]) != "audio/mpeg" or len(mp3) > MAX_MP3_BYTES:
        log.warning("musique : ffmpeg n'a pas converti le WAV (code %s) : %s", code, said)
        raise MusicError("conversion du morceau en MP3 impossible", 502)
    return mp3


def seconds_of(wav: bytes) -> float:
    """La durée d'un WAV PCM d'après son en-tête (octets par seconde du
    bloc `fmt `, taille du bloc `data`) ; 0 si elle ne s'y lit pas."""
    at, rate = 12, 0
    while at + 8 <= len(wav):
        chunk, size = wav[at:at + 4], int.from_bytes(wav[at + 4:at + 8], "little")
        if chunk == b"fmt " and at + 20 <= len(wav):
            rate = int.from_bytes(wav[at + 16:at + 20], "little")
        elif chunk == b"data":
            # Un flux écrit d'un trait déclare parfois 0 ou 0xFFFFFFFF.
            size = min(size, len(wav) - at - 8) if size else len(wav) - at - 8
            return size / rate if rate else 0.0
        at += 8 + size + (size & 1)
    return 0.0


# ── les générations ────────────────────────────────────────────────────

@dataclass
class Job:
    id: str
    owner: str
    request: dict
    created: float = field(default_factory=time.time)
    state: str = "queued"           # queued, running, done, failed, cancelled
    step: str = ""                  # plan (la partition), play (la musique), render (le son)
    progress: int | None = None     # de cette étape, en %, si le backend le dit
    started: float | None = None
    ended: float | None = None
    error: str = ""
    track: dict | None = None
    task: asyncio.Task | None = None

    @property
    def active(self) -> bool:
        return self.state in ("queued", "running")

    def at(self, step: str, percent: int | None = None) -> None:
        """L'étape en cours ; dans une étape, l'avancement ne recule pas
        (deux phases du backend peuvent en faire une seule)."""
        if step == self.step and self.progress is not None:
            percent = max(percent or 0, self.progress)
        self.step, self.progress = step, percent

    def view(self) -> dict:
        """Ce que la page en voit (dates en millisecondes)."""
        ms = lambda t: round(t * 1000) if t else None  # noqa: E731
        return {"id": self.id, "state": self.state, "step": self.step if self.active and self.step else None,
                "progress": self.progress if self.active else None,
                "created": ms(self.created),
                "started": ms(self.started), "ended": ms(self.ended),
                "now": ms(time.time()), "error": self.error or None,
                "track": self.track,
                "request": {k: v for k, v in self.request.items() if k != "score"}}


# Une génération par compte : la dernière, active ou finie depuis moins de
# JOB_TTL.
JOBS: dict[str, Job] = {}
# Le backend ne compose qu'un morceau à la fois.
_GPU = asyncio.Lock()


def _sweep() -> None:
    now = time.time()
    for owner in [o for o, j in JOBS.items()
                  if not j.active and j.ended and now - j.ended > JOB_TTL]:
        del JOBS[owner]


def current(owner: str) -> Job | None:
    _sweep()
    return JOBS.get(owner)


async def _work(job: Job) -> None:
    # L'enregistrement en base, une fois lancé, va au bout même si la page
    # annule : l'état dit alors ce qui est vrai (le morceau est gardé).
    save = None
    try:
        async with _GPU:
            job.state, job.started = "running", time.time()
            req = job.request
            wav, score = await compose(req, job.at)
            mp3 = await to_mp3(wav)
            save = asyncio.ensure_future(asyncio.to_thread(
                library.add, job.owner, req["title"], req["prompt"], req["lyrics"],
                req["duration"], round(seconds_of(wav), 1), req["seed"], score, mp3))
            job.track = await asyncio.shield(save)
            job.state = "done"
    except asyncio.CancelledError:
        if save is None:
            job.state, job.error = "cancelled", "annulée"
        else:
            try:
                job.track, job.state = await save, "done"
            except owned.OwnedError as exc:
                job.state, job.error = "failed", str(exc)
    except (MusicError, owned.OwnedError) as exc:
        job.state, job.error = "failed", str(exc)
    except Exception:
        log.exception("musique : génération %s en échec", job.id)
        job.state, job.error = "failed", "erreur interne du proxy"
    finally:
        job.ended = time.time()


async def start(owner: str, body) -> Job:
    """Lance une génération pour le compte. MusicError : demande invalide
    (400), une génération déjà en cours pour lui (409), file pleine (429),
    bibliothèque pleine (413), musique indisponible (503)."""
    req = request_of(body)
    if not FFMPEG:
        raise MusicError("conversion audio indisponible sur ce proxy (ffmpeg absent)", 503)
    if not await available():
        raise MusicError("le modèle de musique n'est pas disponible", 503)
    if not await asyncio.to_thread(library.room, owner):
        raise MusicError("bibliothèque pleine : supprimez des morceaux", 413)
    # De la vérification à l'inscription, aucune attente : deux requêtes
    # simultanées d'un compte n'en lancent pas deux.
    mine = current(owner)
    if mine is not None and mine.active:
        raise MusicError("une génération est déjà en cours pour ce compte", 409)
    if sum(j.active for j in JOBS.values()) >= QUEUE:
        raise MusicError(f"{QUEUE} générations déjà en file : réessayez plus tard", 429)
    job = Job(secrets.token_urlsafe(12), owner, req)
    JOBS[owner] = job
    job.task = asyncio.create_task(_work(job))
    return job


def cancel(owner: str) -> Job | None:
    """Annule la génération active du compte ; None s'il n'en a pas."""
    job = current(owner)
    if job is None or not job.active or job.task is None:
        return None
    if not job.task.cancelling():   # une seconde demande couperait le DELETE
        job.task.cancel()
    return job
