"""
Les fichiers de la page : le BUILD de Vite (web/dist, construit depuis
web/static par proxy/wasm, `npm run build`) et les runtimes des bacs
(web/static/vendor, hors du build).

    /ui                       dist/index.html (ui/dashboard/page.py)
    /share/<jeton>            dist/share/share.html (ui/share_routes.py)
    /share/static/…           le reste de dist/share : la page partagée ne
                              demande rien hors de /share/
    /ui/static/assets/…       scripts et styles du build, à empreinte dans
                              leur nom : gardés un an (immutable)
    /ui/static/vendor/…       les runtimes WASM, la VM Linux : demandés avec
                              leur empreinte (?v=, vendor/versions.json),
                              l'image disque de la VM par une adresse qui la
                              contient (vendor/@<empreinte>/…)
    /ui/static/…              le reste de dist (icônes, manifeste), sauf ces
                              deux pages : elles ne s'ouvrent qu'à leur
                              adresse, avec leurs en-têtes de sécurité

Hors de assets/ (le fichier résolu, pas le chemin demandé), un fichier est
revalidé à chaque fois : un ETag inchangé rend 304, sans le contenu. L'ETag
est l'empreinte du CONTENU : celui de Starlette suit la date du fichier, que
chaque construction de l'image change — tout serait retéléchargé à chaque
version, et le navigateur, qui revalide ses plages (If-Range), recevrait un
fichier entier là où la VM Linux attend une plage. Vite pose lui-même les
empreintes et les `<link rel="modulepreload">` de la page.

Ouvert sans clé (auth.ui_open) : c'est la page d'entrée qui en a besoin.
"""

import asyncio
import functools
import hashlib
import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response

from ..core.httputil import error_response

router = APIRouter()

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
DIST_DIR = os.path.realpath(os.path.join(WEB_DIR, "dist"))
VENDOR_DIR = os.path.realpath(os.path.join(WEB_DIR, "static", "vendor"))
PREFIX = "/ui/static/"
SHARE = "share/"
PAGES = ("index.html", SHARE + "share.html")
IMMUTABLE = "public, max-age=31536000, immutable"
# vendor/…, avec ou sans l'empreinte dans l'adresse (vendor.js, imageUrl).
_VENDOR = re.compile(r"vendor/(?:@\w+/)?")


def page(name: str = "index.html") -> str | None:
    """Le HTML d'une page construite ; None si le build manque."""
    try:
        with open(os.path.join(DIST_DIR, name), encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _inside(root: str, path: str) -> str | None:
    try:
        full = os.path.realpath(os.path.join(root, path))
    except ValueError:               # un caractère nul
        return None
    return full if full.startswith(root + os.sep) and os.path.isfile(full) else None


@functools.lru_cache(maxsize=1024)
def _digest(full: str, mtime_ns: int, size: int) -> str:
    """L'empreinte d'un fichier, relue s'il a changé. BLOQUANT."""
    with open(full, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()[:32]


@router.api_route(PREFIX + "{path:path}", methods=["GET", "HEAD"])
async def static_file(path: str, request: Request) -> Response:
    return await served(path, request)


async def served(path: str, request: Request, folder: str = "") -> Response:
    """Un fichier du build (de son dossier `folder`) ou de vendor/."""
    if folder:
        full = _inside(os.path.join(DIST_DIR, folder.rstrip("/")), path)
    elif vendor := _VENDOR.match(path):
        full = _inside(VENDOR_DIR, path[vendor.end():])
    else:
        full = _inside(DIST_DIR, path)
    if full is None or full in [os.path.join(DIST_DIR, name) for name in PAGES]:
        return error_response("openai", 404, "not_found", "fichier inconnu")
    assets = tuple(os.path.join(DIST_DIR, part, "assets", "") for part in ("", SHARE))
    cache = IMMUTABLE if full.startswith(assets) else "no-cache"
    stat = os.stat(full)
    etag = f'"{await asyncio.to_thread(_digest, full, stat.st_mtime_ns, stat.st_size)}"'
    response = FileResponse(full, headers={"Cache-Control": cache, "ETag": etag}, stat_result=stat)
    # Une requête de plage (l'image de la VM Linux) a toujours sa plage :
    # un 304 ferait rendre au navigateur la réponse entière.
    if etag in request.headers.get("if-none-match", "") and "range" not in request.headers:
        return Response(status_code=304, headers={"Cache-Control": cache, "ETag": etag})
    return response
