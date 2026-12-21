"""
`code_execution` : le modèle écrit un programme, le proxy le fait tourner
dans un BAC À SABLE et lui rend le code de sortie, la sortie et la liste
des fichiers produits (voir docs/execution-de-code.md).

Le proxy n'exécute RIEN lui-même : il appelle en HTTP le service
`executor` (services/executor/), le seul à avoir un moteur de conteneurs —
sur un réseau interne, sans sortie, sans aucun secret ni volume du proxy.
Entre les deux, un jeton partagé ([tools.code_execution].token).

Un bac PAR CONVERSATION (`call.session` et `call.client`) : il garde ses
FICHIERS d'un appel au suivant, pas ses variables. Sans session, il ne vit
que le temps de l'appel. Un bac expiré est remplacé par un neuf, et le
texte le dit au modèle, qui sinon chercherait ses fichiers.

Les fichiers produits reviennent dans `Result.files` ; le modèle n'en
reçoit que les NOMS — pas d'URL à recopier de travers, ni de jeton dans la
mémoire. Un fichier que le magasin ne garderait pas n'est pas annoncé
comme rendu.

Des fichiers peuvent ENTRER (`files`) : des URL que le PROXY télécharge —
le bac n'a pas de réseau — sous le garde-fou commun (net.download), puis
que l'exécuteur dépose avant le programme. Un fichier refusé n'empêche pas
l'exécution, le texte dit pourquoi ; si AUCUN n'entre, rien n'est exécuté.
Ce que le programme en IMPRIME est lu par le modèle : un texte hostile de
plus, comme une page de web_fetch.

Un programme qui sort en erreur, ou que son délai tue, n'est PAS une
erreur de l'outil : c'est un résultat, que le modèle lit et corrige. Les
codes d'erreur ne disent que les pannes d'ICI (exécuteur non configuré,
injoignable, occupé, arguments, fichiers d'entrée tous refusés).

Sans liaison Responses ni Messages : {"type": "code_execution"} sur
/v1/chat/completions, ou POST /v1/tools/code_execution.

Réservé aux TÂCHES LONGUES ([tools.code_execution].tasks_only) : l'outil
n'existe que pendant un tour de tâche (finish_task.CURRENT), qui l'ajoute
d'office (ui/task_turn.py) ; ni l'API, ni le chat, ni /mcp ne le voient —
un client d'API garde ses propres outils.

Le bac d'une tâche est celui de sa CONVERSATION (session_of), pas celui
que la mémoire des échanges retrouve : une tâche relancée dans la même
conversation le reprend. ui/task_turn.py en garde le dossier de travail
(pack, unpack) quand le bac s'arrête ou ne couvrirait pas la tâche.
"""

import asyncio
import base64
import binascii
import io
import mimetypes
import posixpath
import tarfile
import time
import zlib
from dataclasses import dataclass
from email.message import Message
from urllib.parse import unquote, urlsplit

import httpx2

from .. import prompts
from ..core import config
from ..core.settings import log
from ..storage import files
from . import finish_task, net, provenance
from .contract import Artifact, Call, Result, Tool, ToolError, ToolName

ENABLED = config.flag("tools.code_execution.enabled", False)
TASKS_ONLY = config.flag("tools.code_execution.tasks_only", False)
# Base de l'exécuteur : une adresse de CONFIGURATION, privée.
URL = config.text("tools.code_execution.url", "").rstrip("/")
TOKEN = config.text("tools.code_execution.token", "")
# Délai (s) d'UN programme, demandé à l'exécuteur — qui a le sien, plus
# haut (SANDBOX_TIMEOUT), et ne va jamais au-delà.
TIMEOUT = config.num("tools.code_execution.timeout", 30)
# Le bac peut-il installer des paquets ? Ce que l'outil DIT au modèle ; la
# sortie elle-même s'ouvre côté exécuteur (SANDBOX_EGRESS, egress.py) :
# les deux vont ensemble.
PACKAGES = config.flag("tools.code_execution.packages", False)
# Appels par réponse, comptés à part des outils web (Tool.max_calls).
MAX_CALLS = config.integer("tools.code_execution.max_calls", 8)
# Caractères de sortie rendus au modèle : le début et la fin.
MAX_OUTPUT_CHARS = config.integer("tools.code_execution.max_output_chars",
                                  12_000)
MAX_CODE_CHARS = 200_000
# Ce que l'exécuteur ajoute au délai du programme, au pire : créer le bac
# (60 s), le délai de garde (10 s), lister (15 s) et archiver (30 s) les
# fichiers. Le délai de l'outil (Tool.timeout) couvre le tout.
MARGIN = 120

# Les fichiers d'ENTRÉE (`files`) : des URL téléchargées ici, déposées
# dans le bac. Par appel : leur nombre (0 = le paramètre n'est ni offert
# ni accepté), la taille de chacun, leur taille à eux tous, et le temps
# donné à TOUS les téléchargements. Un fichier au-delà est refusé, jamais
# coupé. L'exécuteur a ses propres bornes (SANDBOX_MAX_INPUT*), qu'il
# applique sans croire celles-ci : les tenir au moins aussi hautes.
MAX_FILES = config.integer("tools.code_execution.max_files", 8)
MAX_FILE_BYTES = config.integer("tools.code_execution.max_file_bytes",
                                20_000_000)
MAX_FILES_BYTES = config.integer("tools.code_execution.max_files_bytes",
                                 40_000_000)
DOWNLOAD_TIMEOUT = config.num("tools.code_execution.download_timeout", 60)
# Téléchargements menés de front.
PARALLEL = 4
# Ce que le dépôt ajoute chez l'exécuteur, au pire : écrire (30 s), retirer
# ce qui est resté à moitié écrit (15 s).
INPUT_MARGIN = 45
USER_AGENT = ("llm-proxy code_execution "
              "(+https://github.com/c4software/llm-proxy)")

NAME = ToolName.CODE_EXECUTION

# La description renvoie le modèle à `web_fetch` et à `ocr` pour ce qui
# n'est qu'à LIRE : vrai seulement là où ils lui sont présentés aussi
# (`present` de prompt).
_READERS = (ToolName.WEB_FETCH, ToolName.OCR)

# Ce que le modèle écrit → le langage de l'exécuteur (sandbox.LANGS).
# Go et Rust ont leur valeur plutôt que de passer par `bash` : l'exécuteur
# compile le source hors du dossier de travail (ni source ni binaire ne
# partent chez l'utilisateur). `bash` reste là pour un projet à plusieurs
# fichiers.
LANGUAGES = {
    "python": "python", "python3": "python", "py": "python",
    "bash": "bash", "shell": "bash", "sh": "sh",
    "javascript": "node", "js": "node", "node": "node", "nodejs": "node",
    "php": "php",
    "go": "go", "golang": "go", "rust": "rust", "rs": "rust",
}
# Ceux que la fonction annonce (`enum`) ; les autres écritures sont
# acceptées sans être promises. Go et Rust s'installent par `devbox
# dev-env`, qui a besoin de la sortie vers les dépôts (`packages`).
OFFERED = ("python", "bash", "javascript", "php") \
    + (("go", "rust") if PACKAGES else ())
_KILLED = {137: "killed — most likely out of memory",
           139: "segmentation fault",
           126: "command cannot be executed",
           127: "command not found"}


def _size(n: int) -> str:
    return f"{n} bytes" if n < 1000 else f"{n / 1000:.1f} kB" \
        if n < 1_000_000 else f"{n / 1_000_000:.1f} MB"


def _clip(text: str, limit: int) -> str:
    """Le début et la fin d'une sortie trop longue : une trace d'erreur
    est à la fin."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return (f"{text[:limit - half]}\n[… {len(text) - limit} characters "
            f"omitted …]\n{text[-half:]}")


def _media_type(name: str, data: bytes) -> str:
    """Une image à ses premiers octets, le reste à son nom."""
    return files.sniff(data) or mimetypes.guess_type(name)[0] \
        or "application/octet-stream"


@dataclass
class Input:
    """Un fichier d'entrée demandé par le modèle, et ce qu'il en est
    advenu : téléchargé (`data`, et son `name` dans le bac), ou refusé
    (`why` : la raison, en anglais, pour le modèle ; `code` : le code
    d'erreur du contrat)."""
    url: str
    name: str = ""          # demandé par le modèle, puis le nom RETENU
    data: bytes = b""
    code: str = ""
    why: str = ""

    def refuse(self, code: str, why: str) -> None:
        # Les messages de net.download commencent souvent par l'URL, que
        # la ligne du texte porte déjà.
        self.code, self.why = code, why.removeprefix(self.url + " ")


def _announced(r) -> int:
    length = r.headers.get("content-length", "")
    return int(length) if length.isdigit() else 0


def input_name(asked: str, url: str, r) -> str:
    """Le nom d'un fichier d'entrée dans le bac, assaini (files.safe_name).
    Dans l'ordre : celui que le modèle a DEMANDÉ ; le dernier élément du
    chemin de l'URL s'il a une extension — le modèle écrit son programme
    dans le même appel, il doit pouvoir prévoir le nom ; celui de
    Content-Disposition ; à défaut le dernier élément, ou «file», avec
    l'extension du type annoncé."""
    last = unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1]
    name = asked or ("." in last.strip(".") and last)
    if not name:
        header = Message()
        try:
            header["content-disposition"] = r.headers.get(
                "content-disposition", "")
            name = header.get_filename() or ""
        except (ValueError, LookupError):   # un filename* mal encodé
            name = ""
    if not name:
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        name = (last or "file") + (
            mimetypes.guess_extension(kind) or "" if kind else "")
    # Ni point (caché) ni tiret (une option) en tête : l'exécuteur les
    # refuse.
    return files.safe_name(name).lstrip("-.") or "file"


async def download(asked: list[Input], settings, transport=None) -> None:
    """Télécharge les fichiers d'entrée, PARALLEL à la fois, sous le
    garde-fou commun (net.download) et dans DOWNLOAD_TIMEOUT pour tous.
    Complète chaque Input : `data` et `name`, ou `code` et `why`. Un
    fichier trop gros, ou qui ferait dépasser le total de l'appel, est
    REFUSÉ, jamais coupé : la moitié d'un CSV se lit sans erreur. Ne lève
    pas."""
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    gate = asyncio.Semaphore(PARALLEL)
    taken = 0       # octets des fichiers déjà retenus

    def limit(r, body: bytes) -> int:
        # Rien d'une réponse en erreur ni d'un fichier annoncé trop gros ;
        # sinon un octet au-delà de ce qui reste permis : de quoi savoir
        # que le fichier le dépasse.
        if not 200 <= r.status_code < 300 or _announced(r) > MAX_FILE_BYTES:
            return 0
        return min(MAX_FILE_BYTES, MAX_FILES_BYTES - taken) + 1

    async def one(item: Input) -> None:
        nonlocal taken
        async with gate:
            left = deadline - time.monotonic()
            try:
                if left <= 0:
                    raise asyncio.TimeoutError
                _, r, body = await asyncio.wait_for(net.download(
                    item.url, settings, timeout=left, limit=limit,
                    user_agent=USER_AGENT, transport=transport), left)
            except asyncio.TimeoutError:
                return item.refuse("not_accessible", (
                    f"took too long to download (all the files of a call "
                    f"have {int(DOWNLOAD_TIMEOUT)} s)."))
            except ToolError as exc:
                return item.refuse(exc.code, exc.message)
        if not 200 <= r.status_code < 300:  # un 3xx sans Location
            return item.refuse("not_accessible",
                               f"returned HTTP {r.status_code}.")
        if max(_announced(r), len(body)) > MAX_FILE_BYTES:
            return item.refuse("unsupported", (
                f"is larger than {MAX_FILE_BYTES} bytes, the limit for a "
                f"file."))
        if not body:
            return item.refuse("unsupported", "is empty.")
        if taken + len(body) > MAX_FILES_BYTES:
            return item.refuse("unsupported", (
                f"would take the files of this call over {MAX_FILES_BYTES} "
                f"bytes in total."))
        taken += len(body)
        item.data, item.name = body, input_name(item.name, item.url, r)

    await asyncio.gather(*(one(item) for item in asked))
    # Deux fichiers du même nom : le second est renommé (data-2.csv), dans
    # l'ordre de la demande — le texte dit au modèle sous quel nom.
    seen = set()
    for item in asked:
        if not item.why:
            stem, dot, ext = item.name.rpartition(".")
            n, name = 1, item.name
            while name.lower() in seen:
                n += 1
                name = f"{stem}-{n}.{ext}" if stem else f"{item.name}-{n}"
            seen.add(name.lower())
            item.name = name


async def execute(body: dict, timeout: float, transport=None) -> httpx2.Response:
    """POST /v1/execute à l'exécuteur, sa réponse telle quelle. Commun à
    code_execution et à `repository` (repository.py), qui y lit ses dépôts.
    Lève ToolError `unavailable` s'il est injoignable."""
    try:
        # trust_env=False : l'exécuteur est une adresse du réseau du proxy,
        # un HTTP_PROXY d'environnement n'a pas à s'en mêler.
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(timeout, connect=5),
                                      transport=transport, trust_env=False) as c:
            return await c.post(f"{URL}/v1/execute",
                                headers={"Authorization": f"Bearer {TOKEN}"}, json=body)
    except httpx2.HTTPError as exc:
        raise ToolError("unavailable", (
            f"the sandbox service is unreachable ({type(exc).__name__}). "
            f"Do not retry now: answer without running code, and say so."))


async def _admin(method: str, path: str, transport=None, **kw):
    """Une route d'administration de l'exécuteur (état, bacs) → son JSON, ou
    None s'il n'a pas pu être joint."""
    try:
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(30, connect=5),
                                      transport=transport, trust_env=False) as c:
            r = await c.request(method, f"{URL}{path}",
                                headers={"Authorization": f"Bearer {TOKEN}"}, **kw)
        if r.status_code != 200:
            raise ValueError(f"HTTP {r.status_code}")
        return r.json()
    except (httpx2.HTTPError, ValueError) as exc:
        log.warning("exécuteur injoignable (%s) : %s %s", exc, method, path)
        return None


async def status(transport=None) -> dict | None:
    """GET /v1/status : l'état de l'exécuteur, ses bornes ; None injoignable."""
    return await _admin("GET", "/v1/status", transport)


async def sessions(client: str | None = None, transport=None) -> list[dict] | None:
    """GET /v1/sessions : ses bacs ouverts (d'un client, ou de tous)."""
    got = await _admin("GET", "/v1/sessions", transport,
                       params={"client": client} if client is not None else None)
    return None if got is None else got.get("data") or []


async def destroy_all(client: str | None = None, transport=None) -> int | None:
    """POST /v1/destroy_all : tous ses bacs (d'un client, ou de tous)."""
    got = await _admin("POST", "/v1/destroy_all", transport,
                       json={"client": client} if client is not None else {})
    return None if got is None else int(got.get("destroyed") or 0)


async def destroy(client: str, session: str, transport=None) -> bool | None:
    """POST /v1/destroy : le bac de (client, session) détruit, ses fichiers
    avec lui. → vrai s'il existait, faux sinon ; None si l'exécuteur n'a pas
    pu être joint (le bac expirera de lui-même)."""
    got = await _admin("POST", "/v1/destroy", transport,
                       json={"client": client, "session": session})
    return None if got is None else bool(got.get("destroyed"))


async def peek(client: str, session: str, transport=None) -> dict | None:
    """POST /v1/peek : les fichiers du dossier de travail du bac de
    (client, session), lus sans attendre l'exécution en cours → {"open",
    "files": [{"name", "data" (octets)}], "skipped"} ; `open` faux : pas de
    bac. None : l'exécuteur n'a pas pu être joint, ou ne sait pas (trop
    ancien)."""
    got = await _admin("POST", "/v1/peek", transport,
                       json={"client": client, "session": session})
    if not isinstance(got, dict):
        return None
    files = []
    for f in got.get("files") if isinstance(got.get("files"), list) else ():
        try:
            files.append({"name": f["name"] + "",
                          "data": base64.b64decode(f["data"], validate=True)})
        except (TypeError, KeyError, ValueError, binascii.Error):
            continue
    skipped = got.get("skipped")
    return {"open": got.get("open") is True, "files": files,
            "skipped": [s for s in skipped if isinstance(s, dict)]
            if isinstance(skipped, list) else []}


def session_of(cid: str) -> str:
    """Le bac de la conversation `cid` de la page (tools.Call.session)."""
    return "conversation-" + cid


# L'archive du dossier de travail : faite dans un dossier temporaire puis
# posée dans /work, d'où l'exécuteur rend les fichiers produits. Elle porte
# les ENTRÉES de /work, pas « . » : dépliée, elle ne touche pas au dossier
# lui-même (à root dans le bac). Ni caches ni dépendances installées.
# Code 3 : rien à archiver.
WORKSPACE = "workspace.tar.gz"
_SKIP = ("__pycache__", "node_modules", ".cache")
_PACK = "\n".join((
    "set -e",
    "cd /work",
    f"rm -rf {WORKSPACE}",
    "d=$(mktemp -d)",
    "trap 'rm -rf \"$d\"' EXIT",
    "find . -mindepth 1 -maxdepth 1 ! -name .sbx_stamp "
    + " ".join(f"! -name {n}" for n in _SKIP) + " -printf '%P\\0' > \"$d/list\"",
    "[ -s \"$d/list\" ] || exit 3",
    "tar czf \"$d/a\" " + " ".join(f"--exclude={n}" for n in _SKIP)
    + " --null -T \"$d/list\"",
    f"mv \"$d/a\" {WORKSPACE}"))
_UNPACK = "\n".join((
    "cd /work",
    f"tar xzf {WORKSPACE} --no-same-owner --no-same-permissions; rc=$?",
    f"rm -f {WORKSPACE}",
    "exit $rc"))
# Bornes de l'archive relue par le proxy : de quoi remplir le /work d'un bac
# (SANDBOX_WORK_SIZE, 256 Mo), pas davantage.
WORKSPACE_MAX_UNPACKED = 256_000_000
WORKSPACE_MAX_ENTRIES = 20_000


def clean(data: bytes) -> bytes | None:
    """L'archive venue d'un bac — HOSTILE : un programme peut la remplacer —
    refaite : ses seuls fichiers réguliers et dossiers, sous des chemins
    relatifs sans `..`, sans propriétaire ni droits particuliers. None :
    illisible, ou au-delà de WORKSPACE_MAX_UNPACKED / _ENTRIES ; b"" : rien
    de gardé."""
    out = io.BytesIO()
    total = entries = kept = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as src, \
                tarfile.open(fileobj=out, mode="w:gz") as dst:
            for m in src:
                entries += 1
                total += max(m.size, 0)
                if entries > WORKSPACE_MAX_ENTRIES or total > WORKSPACE_MAX_UNPACKED:
                    return None
                name = posixpath.normpath(m.name)
                if name in (".", "") or name.startswith(("/", "../")) or name == ".." \
                        or not (m.isfile() or m.isdir()):
                    continue
                info = tarfile.TarInfo(name)
                info.mtime = int(m.mtime) if 0 <= m.mtime < 2 ** 33 else 0
                if m.isdir():
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    dst.addfile(info)
                else:
                    info.size, info.mode = m.size, 0o755 if m.mode & 0o111 else 0o644
                    dst.addfile(info, src.extractfile(m))
                kept += 1
    except (tarfile.TarError, EOFError, OSError, zlib.error):
        return None
    return out.getvalue() if kept else b""


def _decoded(data) -> bytes | None:
    """Le fichier produit (base64) → clean(octets), ou None."""
    try:
        return clean(base64.b64decode(data or "", validate=True))
    except (binascii.Error, ValueError, TypeError):
        return None


async def _workspace(client: str, session: str, code: str, inputs=(),
                     transport=None) -> dict | None:
    """Un programme du proxy dans le bac de (client, session) → la réponse
    de l'exécuteur, ou None (injoignable, en erreur)."""
    body = {"client": client, "session": session, "language": "bash",
            "code": code, "timeout": TIMEOUT}
    if inputs:
        body["inputs"] = list(inputs)
    try:
        r = await execute(body, TIMEOUT + MARGIN + INPUT_MARGIN, transport)
        doc = r.json() if r.status_code == 200 else None
    except (ToolError, ValueError):
        doc = None
    if not isinstance(doc, dict):
        log.warning("code_execution : dossier de travail du bac %s inaccessible", session)
        return None
    return doc


async def pack(client: str, session: str, transport=None) -> bytes | None:
    """L'archive (tar.gz, refaite par `clean`) du dossier de travail du bac
    de (client, session). b"" : rien à garder (pas de bac, dossier vide) ;
    None : l'archivage a échoué (exécuteur injoignable, archive au-delà
    des bornes, illisible)."""
    bacs = await sessions(client, transport)
    if bacs is None:
        return None
    if not any(b.get("session") == session for b in bacs):
        return b""
    doc = await _workspace(client, session, _PACK, transport=transport)
    if doc is None:
        return None
    if doc.get("fresh") is True:          # expiré entre-temps : rien à garder
        await destroy(client, session, transport)
        return b""
    if doc.get("exit_code") == 3:
        return b""
    for f in doc.get("files") if isinstance(doc.get("files"), list) else ():
        if isinstance(f, dict) and f.get("name") == WORKSPACE:
            data = await asyncio.to_thread(_decoded, f.get("data"))
            if data is None:
                log.warning("code_execution : archive du bac %s illisible ou hors "
                            "bornes", session)
            return data
    log.warning("code_execution : dossier de travail du bac %s non archivé "
                "(code %s, %s)", session, doc.get("exit_code"),
                str(doc.get("skipped") or doc.get("output") or "")[:300])
    return None


async def unpack(client: str, session: str, data: bytes, transport=None) -> bool:
    """L'archive `data` (pack) dépliée dans /work du bac de (client,
    session) → vrai si elle l'a été."""
    doc = await _workspace(client, session, _UNPACK, [
        {"name": WORKSPACE, "data": base64.b64encode(data).decode("ascii")}], transport)
    if doc is not None and doc.get("exit_code") != 0:
        log.warning("code_execution : archive non dépliée dans le bac %s (code %s)",
                    session, doc.get("exit_code"))
    return doc is not None and doc.get("exit_code") == 0


def render(doc: dict, timeout: float, session: bool, inputs=()) -> Result:
    """La réponse de l'exécuteur → le Result. Le TEXTE d'abord : l'issue,
    l'état du bac, les fichiers, puis la sortie en dernier — si le texte
    est coupé plus loin ([tools].max_result_chars), c'est elle qui l'est.
    `inputs` : les Input de l'appel, téléchargés ou non.
    Tout ce qui vient du bac est HOSTILE : chaque champ est vérifié."""
    code = doc.get("exit_code")
    if doc.get("timed_out") is True:
        lines = [f"Timed out: the program was killed after {int(timeout)} s."]
    elif isinstance(code, int) and not isinstance(code, bool):
        lines = [f"Exit code: {code}"
                 + (f" ({_KILLED[code]})" if code in _KILLED else "")]
    else:
        raise ToolError("unavailable", "the sandbox returned an unreadable "
                                       "answer. Do not retry now.")
    if not session:
        lines.append("Sandbox: single-use — nothing is kept after this call.")
    elif doc.get("reset") is True:
        lines.append("Sandbox: destroyed by this run — its files are gone, "
                     "the next call starts in an empty one.")
    elif doc.get("fresh") is True:
        lines.append("Sandbox: new and empty — no file from an earlier call "
                     "exists here.")

    # Les fichiers d'entrée : ceux que l'exécuteur DIT avoir déposés. Sans
    # liste `inputs` dans sa réponse, l'exécuteur ne connaît pas le dépôt :
    # il a lancé le programme sans eux.
    placed = doc.get("inputs")
    placed = {f.get("name") for f in placed if isinstance(f, dict)} \
        if isinstance(placed, list) else None
    refused = {f.get("name"): str(f.get("reason") or "")
               for f in (doc.get("rejected") or ())
               if isinstance(f, dict)} \
        if isinstance(doc.get("rejected"), list) else {}
    copied, missing = [], []
    for item in inputs:
        if item.why:
            missing.append((item.url, item.why))
        elif placed is None:
            missing.append((item.url, "the sandbox service is too old to "
                                      "receive files."))
        elif item.name in placed:
            copied.append(item)
        else:
            missing.append((item.url, "the sandbox did not accept it ("
                            + (refused.get(item.name) or "could not be "
                               "written")[:100] + ")."))
    if copied:
        lines.append("Files copied into the working directory before the "
                     "run (kept there for the next calls):" if session else
                     "Files copied into the working directory before the "
                     "run:")
        lines += [f"- {item.name} ({_size(len(item.data))}), from "
                  f"{item.url[:300]}" for item in copied]
    if missing:
        lines.append("Files NOT copied — the program ran without them:")
        lines += [f"- {url[:300]}: {why}" for url, why in missing]

    kept, lost = [], []
    for f in doc.get("files") if isinstance(doc.get("files"), list) else ():
        name = f.get("name") if isinstance(f, dict) else None
        if not isinstance(name, str) or not name:
            continue
        try:
            data = base64.b64decode(f.get("data") or "", validate=True)
        except (binascii.Error, ValueError, TypeError):
            lost.append((name, "could not be read"))
            continue
        why = files.refusal(len(data))
        if why:
            lost.append((name, why))
            continue
        served = files.safe_name(name)
        kept.append((name, Artifact(served, _media_type(served, data), data)))
    for f in doc.get("skipped") if isinstance(doc.get("skipped"), list) else ():
        if isinstance(f, dict) and isinstance(f.get("name"), str):
            lost.append((f["name"], str(f.get("reason") or "not returned")))
    if kept:
        lines.append("Files delivered to the user (shown with your answer; "
                     "do not write links or paths to them):")
        lines += [f"- {name} ({a.media_type}, {_size(len(a.data))})"
                  for name, a in kept]
    if lost:
        lines.append("Files NOT delivered to the user:")
        lines += [f"- {name[:200]}: {why}" for name, why in lost[:20]]

    output = doc.get("output")
    output = output if isinstance(output, str) else ""
    lines.append("Output:")
    lines.append(_clip(output, MAX_OUTPUT_CHARS) if output.strip()
                 else "(no output)")
    return Result("\n".join(lines), files=tuple(a for _, a in kept), meta={
        "exit_code": code if doc.get("timed_out") is not True else None,
        "timed_out": doc.get("timed_out") is True,
        "fresh": doc.get("fresh") is True,
        "files": [name for name, _ in kept],
        **({"inputs": [item.name for item in copied]} if inputs else {})})


class CodeExecution(Tool):
    name = NAME

    @property
    def enabled(self) -> bool:
        return ENABLED and (not TASKS_ONLY or finish_task.CURRENT.get() is not None)

    @property
    def timeout(self) -> float:
        # Le pire : télécharger les fichiers d'entrée, puis l'exécuteur.
        return TIMEOUT + MARGIN + DOWNLOAD_TIMEOUT + INPUT_MARGIN

    @property
    def max_calls(self) -> int:
        return MAX_CALLS

    def prompt(self, present) -> str:
        readers = [name for name in _READERS if name in present]
        # Les fichiers d'une URL : dit en ordre, pas en possibilité — un
        # modèle à qui l'on disait seulement « list it in `files` »
        # téléchargeait depuis le bac, puis recopiait le fichier lu par
        # web_fetch.
        files_hint = prompts.text(
            "code_execution.files_hint",
            readers_hint=prompts.text("code_execution.readers_hint", readers=" or ".join(readers))
            if readers else "") if MAX_FILES > 0 else ""
        return prompts.text(
            "code_execution.description", files_hint=files_hint, timeout=int(TIMEOUT),
            network=prompts.text("code_execution.network_packages") if PACKAGES
            else prompts.text("code_execution.network_closed"))

    def parameters(self, present) -> dict:
        return prompts.resolve({
            "type": "object",
            "properties": {
                "language": {
                    "type": "string",
                    "enum": list(OFFERED),
                    "description": prompts.ref("code_execution.param.language")},
                "code": {
                    "type": "string",
                    "description": prompts.ref("code_execution.param.code")},
                **({"files": {
                    "type": "array",
                    "description": prompts.ref("code_execution.param.files"),
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string",
                                    "description": prompts.ref("code_execution.param.files.url")},
                            "name": {"type": "string",
                                     "description": prompts.ref("code_execution.param.files.name")},
                        },
                        "required": ["url"],
                    }}} if MAX_FILES > 0 else {}),
            },
            "required": ["language", "code"],
        }, max_files=MAX_FILES, max_file_size=_size(MAX_FILE_BYTES),
            network=prompts.text("code_execution.param.code.network_packages")
            if PACKAGES else prompts.text("code_execution.param.code.network_closed"))

    def summary(self, args: dict, result: Result | None = None) -> dict:
        return {"type": NAME, "language": str(args.get("language") or "")}

    async def run(self, args: dict, call: Call, transport=None,
                  downloads=None) -> Result:
        """`transport`, `downloads` : pour les tests — les transports
        httpx2 vers l'exécuteur et vers le web."""
        language = args.get("language")
        language = LANGUAGES.get(language.strip().lower()) \
            if isinstance(language, str) else None
        if language is None:
            raise ToolError("invalid_input", "`language` must be one of "
                                             + ", ".join(OFFERED) + ".")
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ToolError("invalid_input", "`code` is required: the "
                                             "complete program to run.")
        if len(code) > MAX_CODE_CHARS:
            raise ToolError("invalid_input", f"`code` is longer than "
                                             f"{MAX_CODE_CHARS} characters.")
        inputs = self._inputs(args.get("files"))
        if not URL or not TOKEN:
            raise ToolError("unavailable",
                            "code execution is not configured on this proxy.")
        # Comme une lecture : une URL d'entrée n'ouvre qu'un site connu de
        # la conversation (provenance) — sinon sa query string ferait
        # sortir la conversation.
        for item in inputs:
            try:
                provenance.check(item.url, call)
            except ToolError as exc:
                item.refuse(exc.code, exc.message)
        await download([item for item in inputs if not item.why],
                       call.settings, transport=downloads)
        ready = [item for item in inputs if not item.why]
        if inputs and not ready:
            # Le programme était écrit pour ces fichiers : sans aucun
            # d'eux il ne ferait qu'échouer, en consommant un appel.
            codes = {item.code for item in inputs}
            raise ToolError(
                codes.pop() if len(codes) == 1 else "not_accessible",
                "the program was NOT run: none of its files could be "
                "copied into the sandbox.\n" + "\n".join(
                    f"- {item.url[:300]}: {item.why}" for item in inputs))
        body = {"client": call.client, "session": call.session,
                "language": language, "code": code, "timeout": TIMEOUT}
        if ready:
            # Absent sans fichier : un exécuteur sans dépôt reste compatible.
            body["inputs"] = [
                {"name": item.name,
                 "data": base64.b64encode(item.data).decode("ascii")}
                for item in ready]
        r = await execute(body, TIMEOUT + MARGIN - 5 + (INPUT_MARGIN if ready else 0),
                          transport)
        if r.status_code == 429:
            raise ToolError("too_many_requests", (
                "every sandbox is busy. Try again once, later in this "
                "answer, or answer without running code."))
        if r.status_code == 413 and ready:
            # Les bornes d'ici dépassent celles de l'exécuteur : à régler
            # par celui qui déploie, et à contourner par le modèle.
            log.warning("code_execution : l'exécuteur refuse %d octets de "
                        "fichiers d'entrée (HTTP 413) — [tools.code_execution]"
                        ".max_files_bytes dépasse son "
                        "SANDBOX_MAX_INPUT_TOTAL_BYTES",
                        sum(len(item.data) for item in ready))
            raise ToolError("unsupported", (
                "the program was NOT run: its files are larger, together, "
                "than the sandbox accepts in one call. Pass fewer or "
                "smaller files."))
        if r.status_code != 200:
            # Le détail (un message de podman, un jeton refusé) est pour
            # le journal du proxy, pas pour le modèle.
            log.warning("code_execution : l'exécuteur a répondu HTTP %d — %s",
                        r.status_code, r.text[:400])
            raise ToolError("unavailable", (
                f"the sandbox service failed (HTTP {r.status_code}). Do not "
                f"retry now: answer without running code, and say so."))
        try:
            doc = r.json()
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            raise ToolError("unavailable", "the sandbox returned an "
                                           "unreadable answer. Do not retry now.")
        return render(doc, TIMEOUT, bool(call.session), inputs)

    @staticmethod
    def _inputs(asked) -> list[Input]:
        """`files` du modèle → les Input à télécharger. Chaque entrée : un
        objet {"url", "name"?} — ou une URL nue, acceptée sans être
        promise. Lève ToolError `invalid_input`."""
        if asked is None or asked == []:
            return []
        if MAX_FILES <= 0:
            raise ToolError("invalid_input", "this proxy does not copy files "
                                             "into the sandbox: call again "
                                             "without `files`.")
        if not isinstance(asked, list):
            raise ToolError("invalid_input", "`files` must be a list of "
                                             '{"url": …} objects.')
        if len(asked) > MAX_FILES:
            raise ToolError("invalid_input", f"`files` has more than "
                                             f"{MAX_FILES} entries, the limit "
                                             f"for one call.")
        inputs = []
        for entry in asked:
            url, name = (entry.get("url"), entry.get("name")) \
                if isinstance(entry, dict) else (entry, None)
            if not isinstance(url, str) or not url.strip() \
                    or not isinstance(name, (str, type(None))):
                raise ToolError("invalid_input", (
                    "each entry of `files` must be an object with a `url` "
                    "(an http(s) URL) and, optionally, a `name`."))
            url = url.strip()
            inputs.append(Input("https://" + url if url.startswith("www.")
                                else url, (name or "").strip()))
        return inputs


TOOL = CodeExecution()
