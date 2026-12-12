"""
L'onglet MUSIQUE de la page : composer un morceau (style, paroles) par le
modèle de musique d'un backend ([music].model = "<backend>/<modèle>"), le
garder dans la bibliothèque du compte (storage/music.py). Les routes sont
dans ui/music_routes.py ; ici, ce qu'elles mènent.

DISPONIBLE (`available`) quand [music].model est rempli ET que son backend
le liste dans son catalogue (catalog.fetch_models, gardé
[proxy].catalog_ttl) : un modèle configuré mais pas encore servi ne montre
rien. C'est la condition de l'onglet (/ui/session, `music`).

LE BACKEND. La route est celle de la capacité `audio_generation` de gufo,
expérimentale (ses champs peuvent changer d'une version à l'autre) :
`POST /v1/audio/music`, un JOB que `Prefer: wait=<s>` fait tenir dans la
réponse au POST. Fini dans le délai : 200 et le WAV ; délai écoulé : 202
et l'objet du job (`id`), dont on demande l'annulation (`DELETE`, avec
`model` dans le corps pour llama-swap qui route sur lui ; un refus est
journalisé). Pas de sondage du job : derrière llama-swap, un GET sans
`model` dans le corps ne trouve pas son serveur ; le POST qui attend, si.
LIMITE : le proxy ne connaît l'`id` du job que par ce 202. Une génération
annulée par la page, ou abandonnée au délai du proxy lui-même ([music].
timeout, si le backend ne rend pas son 202 avant), ferme seulement la
requête : le job peut continuer sur le backend, et le proxy tient alors
le GPU pour libre (la génération suivante attend dans la file du
backend). Erreurs : 400 avant
tout calcul (le champ refusé est nommé dans `error.param`), 404 modèle
inconnu, 429 file pleine, 409 job annulé, 500 échec. La graine est
TOUJOURS envoyée (tirée ici si la page n'en donne pas) : sans elle, YuE2
prend toujours la même, et « Régénérer » ne changerait rien.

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

LES AIDES (`assist`). « Écrire les paroles » et « Proposer un style »
demandent au modèle de chat [music].assist_model (à défaut
[ui].chat_model) un texte que la page met dans le champ, modifiable ; les
consignes sont dans le catalogue des prompts (music.lyrics, music.style).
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

from .. import prompts
from ..core import config
from ..core.settings import is_exempt, log
from ..storage import files, music as library, owned, stats
from ..tools import ffmpeg
from ..upstream import backends, catalog, quotas
from .dashboard.page import UI_CHAT_MODEL

# «<backend>/<modèle>», préfixé comme tout modèle du proxy. Vide : pas
# d'onglet.
MODEL = config.text("music.model", "").strip()
# Le modèle de chat des aides ; vide : [ui].chat_model ; les deux vides :
# pas d'aide.
ASSIST_MODEL = config.text("music.assist_model", "").strip()
# Durée (s) d'un morceau au plus, et celle proposée par défaut.
MAX_SECONDS = config.integer("music.max_seconds", 180)
SECONDS = config.integer("music.seconds", 90)
# Délai (s) de la requête au backend : chargement du modèle, file du
# backend et composition. Le backend tient le POST un peu moins longtemps
# (WAIT_MARGIN), pour rendre son 202 avant que le proxy ne coupe.
TIMEOUT = config.num("music.timeout", 900)
WAIT_MARGIN = 15
# Générations en file ou en cours, tous comptes confondus.
QUEUE = config.integer("music.queue", 4)
# Octets du WAV lu du backend au plus (tenu en mémoire le temps de la
# conversion) ; au-delà, refusé.
MAX_WAV_BYTES = config.integer("music.max_wav_bytes", 200_000_000)
# Le binaire : un nom cherché dans PATH, ou un chemin. Cherché UNE fois, à
# l'import : «» = pas de conversion, donc pas de génération.
FFMPEG = shutil.which(config.text("music.ffmpeg", "ffmpeg").strip() or "ffmpeg") or ""
CONVERT_TIMEOUT = config.num("music.convert_timeout", 120)
# Délai (s) d'une aide (paroles, style) par le modèle de chat.
ASSIST_TIMEOUT = config.num("music.assist_timeout", 120)
MP3_BITRATE = "192k"
# Le MP3 d'un morceau au plus, et ce qu'il tient à 192 kbit/s (24 000
# octets par seconde) : la borne de [music].max_seconds.
MAX_MP3_BYTES = 90_000_000
MP3_SECONDS = MAX_MP3_BYTES // 24_000
MAX_PROMPT_CHARS = 1000
MAX_LYRICS_CHARS = 6000
MAX_IDEA_CHARS = 2000
JOB_TTL = 3600
PATH = "/v1/audio/music"
# Les endpoints des lignes de statistiques.
ENDPOINT = "/ui/music/jobs"
ASSIST_ENDPOINT = "/ui/music/assist"

if not 0 < SECONDS <= MAX_SECONDS <= MP3_SECONDS:
    raise SystemExit(
        f"{config.CONFIG_PATH} : music.seconds doit être entre 1 et "
        f"max_seconds, et max_seconds au plus {MP3_SECONDS} (reçu {SECONDS}, "
        f"{MAX_SECONDS})")
if QUEUE < 1:
    raise SystemExit(f"{config.CONFIG_PATH} : music.queue doit être 1 au moins "
                     f"(reçu {QUEUE})")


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


def assist_model() -> str:
    """Le modèle des aides, «» s'il n'y en a pas."""
    return ASSIST_MODEL or UI_CHAT_MODEL or ""


def limits() -> dict:
    """Les bornes que la page applique (et que le proxy revérifie)."""
    return {"max_seconds": MAX_SECONDS, "seconds": SECONDS,
            "max_prompt_chars": MAX_PROMPT_CHARS,
            "max_lyrics_chars": MAX_LYRICS_CHARS,
            "max_idea_chars": MAX_IDEA_CHARS,
            "library_max_bytes": library.MAX_LIBRARY_BYTES,
            "assist": bool(assist_model())}


# ── la demande ─────────────────────────────────────────────────────────

def _text(body: dict, name: str, limit: int) -> str:
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise MusicError(f"« {name} » doit être un texte")
    if len(value) > limit:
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
    """La demande de la page, vérifiée : {title, prompt, lyrics, duration,
    seed}. Le titre est tiré de l'idée (`idea`), à défaut du style ; la
    graine est tirée si la page n'en donne pas."""
    if not isinstance(body, dict):
        raise MusicError("corps JSON attendu : {prompt, idea?, lyrics?, duration?, seed?}")
    prompt = _text(body, "prompt", MAX_PROMPT_CHARS)
    if not prompt:
        raise MusicError("le style (« prompt ») est requis")
    seed = _integer(body, "seed", 0, 2**31 - 1)
    return {"title": title_of(_text(body, "idea", MAX_IDEA_CHARS)) or title_of(prompt),
            "prompt": prompt,
            "lyrics": _text(body, "lyrics", MAX_LYRICS_CHARS),
            "duration": _integer(body, "duration", 1, MAX_SECONDS) or SECONDS,
            "seed": secrets.randbelow(2**31) if seed is None else seed}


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
    """Demande l'annulation d'un job que le délai a abandonné, au mieux :
    il occupe le GPU pour rien. `model` part dans le corps : llama-swap
    route sur lui. Un refus est journalisé, rien de plus."""
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", job_id):
        log.warning("musique : job abandonné sans identifiant lisible, non annulé")
        return
    try:
        r = await backend.client.request(
            "DELETE", f"{PATH}/{job_id}", json={"model": model},
            headers=backend.auth_headers(),
            timeout=httpx2.Timeout(10, connect=backend.connect_timeout))
    except httpx2.HTTPError as exc:
        log.warning("musique : job %s non annulé (%s)", job_id, type(exc).__name__)
        return
    if not 200 <= r.status_code < 300:
        log.warning("musique : job %s non annulé (HTTP %d : %s)", job_id,
                    r.status_code, r.text[:200])


async def compose(req: dict) -> bytes:
    """La demande au modèle de musique → les octets du WAV. Le limiteur
    d'un backend à quotas, puis une ligne de statistiques, quelle que
    soit l'issue. Le corps d'une erreur du backend va au journal ; la
    page n'en a que le statut et le champ refusé."""
    routed = _route(MODEL)
    if routed is None:
        raise MusicError("génération de musique non configurée ([music].model)", 503)
    backend, model = routed
    fields = {"model": model, "prompt": req["prompt"], "duration": req["duration"],
              "seed": req["seed"], "response_format": "wav",
              **({"lyrics": req["lyrics"]} if req["lyrics"] else {})}
    started = time.monotonic()
    # 504 : l'attente a été abandonnée (délai, annulation) avant la réponse.
    status = 504
    elapsed = lambda: int(time.monotonic() - started)  # noqa: E731
    try:
        if backend.quotas and not is_exempt(PATH):
            try:    # une requête, coût 1 : un morceau n'est pas des tokens
                await backend.quota_state.get_limiter({"model": model}).acquire(1)
            except quotas.QuotaWaitTooLong:
                status = 429
                raise MusicError("le modèle de musique a atteint sa limite de débit", 429)
        body = bytearray()
        try:
            async with backend.client.stream(
                    "POST", PATH, json=fields,
                    headers={**backend.auth_headers(),
                             "Prefer": f"wait={max(int(TIMEOUT) - WAIT_MARGIN, 1)}"},
                    timeout=httpx2.Timeout(TIMEOUT, connect=backend.connect_timeout)) as r:
                status = r.status_code
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_WAV_BYTES:
                        break
        except httpx2.TimeoutException:
            raise MusicError(f"le modèle de musique n'a pas répondu en {elapsed()} s", 504)
        except httpx2.HTTPError as exc:
            status = 502 if backend.quotas else 503
            log.warning("musique : backend %s injoignable (%s)", backend.name,
                        type(exc).__name__)
            raise MusicError("le backend du modèle de musique est injoignable", 502)
        body = bytes(body)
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
        if files.sniff_audio(body[:12]) != "audio/wav":
            log.warning("musique : %s n'a pas rendu un WAV (%d octets, début %r)",
                        MODEL, len(body), body[:12])
            raise MusicError("le modèle de musique n'a pas rendu d'audio lisible", 502)
        return body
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
    started: float | None = None
    ended: float | None = None
    error: str = ""
    track: dict | None = None
    task: asyncio.Task | None = None

    @property
    def active(self) -> bool:
        return self.state in ("queued", "running")

    def view(self) -> dict:
        """Ce que la page en voit (dates en millisecondes)."""
        ms = lambda t: round(t * 1000) if t else None  # noqa: E731
        return {"id": self.id, "state": self.state, "created": ms(self.created),
                "started": ms(self.started), "ended": ms(self.ended),
                "now": ms(time.time()), "error": self.error or None,
                "track": self.track, "request": self.request}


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
            wav = await compose(req)
            mp3 = await to_mp3(wav)
            save = asyncio.ensure_future(asyncio.to_thread(
                library.add, job.owner, req["title"], req["prompt"], req["lyrics"],
                req["duration"], round(seconds_of(wav), 1), req["seed"], mp3))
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
    job.task.cancel()
    return job


# ── les aides ──────────────────────────────────────────────────────────

_FENCE = re.compile(r"\A```[^\n]*\n(.*?)\n?```\s*\Z", re.S)


def _clean(text: str) -> str:
    """La réponse du modèle, sans bloc de code ni guillemets autour."""
    text = text.strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1).strip()
    return text.strip('"«» ').strip()


async def assist(kind: str, body) -> str:
    """« lyrics » ou « style » : le texte proposé par le modèle de chat.
    MusicError sinon."""
    if kind not in ("lyrics", "style"):
        raise MusicError("aide inconnue : « lyrics » ou « style »", 404)
    if not isinstance(body, dict):
        raise MusicError("corps JSON attendu : {idea, prompt?, lyrics?, duration?}")
    idea = _text(body, "idea", MAX_IDEA_CHARS)
    style = _text(body, "prompt", MAX_PROMPT_CHARS)
    lyrics = _text(body, "lyrics", MAX_LYRICS_CHARS)
    if not idea and not (style or lyrics):
        raise MusicError("décrivez d'abord l'idée du morceau")
    duration = _integer(body, "duration", 1, MAX_SECONDS) or SECONDS
    address = assist_model()
    routed = _route(address)
    if routed is None:
        raise MusicError("aucun modèle de chat pour les aides ([music].assist_model)", 503)
    backend, model = routed
    if kind == "lyrics":
        content = prompts.text("music.lyrics", idea=idea or "-", style=style or "-",
                               seconds=duration, lines=max(4, duration // 5))
    else:
        content = prompts.text("music.style", idea=idea or "-",
                               lyrics_hint=prompts.text("music.style_lyrics", lyrics=lyrics)
                               if lyrics else "")
    started, status, usage = time.monotonic(), 504, {}
    try:
        if backend.quotas and not is_exempt(ASSIST_ENDPOINT):
            try:
                await backend.quota_state.get_limiter({"model": model}).acquire(1)
            except quotas.QuotaWaitTooLong:
                status = 429
                raise MusicError("le modèle de chat a atteint sa limite de débit", 429)
        try:
            r = await backend.client.post(
                "/v1/chat/completions", headers=backend.auth_headers(),
                json={"model": model, "stream": False, "max_tokens": 2000,
                      "messages": [{"role": "user", "content": content}]},
                timeout=httpx2.Timeout(ASSIST_TIMEOUT, connect=backend.connect_timeout))
        except httpx2.HTTPError as exc:
            status = 502
            log.warning("musique : aide, backend %s injoignable (%s)", backend.name,
                        type(exc).__name__)
            raise MusicError("le modèle de chat est injoignable", 502)
        status = r.status_code
        if status >= 400:
            log.warning("musique : aide, %s a répondu %d : %s", backend.name, status,
                        r.text[:300])
            raise MusicError(f"le modèle de chat a refusé la demande (HTTP {status})",
                             429 if status == 429 else 502)
        try:
            doc = r.json()
            text = doc["choices"][0]["message"]["content"]
            usage = doc.get("usage") or {}
        except (ValueError, LookupError, TypeError):
            text = None
        if not isinstance(text, str) or not _clean(text):
            raise MusicError("le modèle de chat n'a rien proposé", 502)
        return _clean(text)
    finally:
        try:
            stats.record(address, backend.name, model, ASSIST_ENDPOINT, status,
                         time.monotonic() - started,
                         int(usage.get("prompt_tokens") or 0),
                         int(usage.get("completion_tokens") or 0), True, False)
        except Exception:
            log.exception("stats : aide de la musique non enregistrée")
