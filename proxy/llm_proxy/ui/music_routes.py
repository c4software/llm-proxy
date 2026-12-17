"""
Les routes de l'onglet MUSIQUE (ui/music.py, storage/music.py), sous /ui
pour la session : toujours le compte connecté. Sans [music].model, toutes
répondent 404. Le lancement d'une génération exige en plus que le
backend liste le modèle (`available`) ; la bibliothèque (liste, écoute,
suppression) reste ouverte quand il ne répond pas. Les écritures qui
dépensent exigent un corps JSON (json_only) : une page tierce ne peut pas
les déclencher.

  GET    /ui/music                     bornes, génération en cours, bibliothèque
  POST   /ui/music/jobs                {prompt, title?, lyrics?, score?,
                                       seed?} → 202,
                                       la génération
  POST   /ui/music/score               {score, sung} → la partition au format
                                       du modèle, et ce qui gêne
  GET    /ui/music/jobs/current        la génération du compte (ou null)
  DELETE /ui/music/jobs/current        l'annule
  GET    /ui/music/tracks/{id}/audio   le MP3 (?download=1 : en pièce jointe),
                                       en entier ou par partie (Range)
  DELETE /ui/music/tracks/{id}         le supprime
"""

import asyncio
import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from ..access.auth import ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..storage import files, music as library
from . import music
from .conversation_routes import run

router = APIRouter()

# Le corps d'une demande de génération, au plus (413 au-delà) : la seule
# borne du style, qui n'en a pas à lui ; les paroles et le titre ont les
# leurs (ui/music.py).
MAX_BODY = 1_000_000


async def _body(request: Request) -> tuple[bytes | None, Response | None]:
    """Le corps de la requête, lu jusqu'à MAX_BODY → (octets, None), ou
    (None, la réponse 413) au-delà."""
    too_large = error_response("openai", 413, "request_too_large",
                               f"demande de plus de {MAX_BODY} octets")
    try:
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return None, too_large
    except ValueError:
        return None, error_response("openai", 400, "invalid_request_error",
                                    "content-length illisible")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            return None, too_large
    return bytes(raw), None


def _unset() -> Response | None:
    if not music.MODEL:
        return error_response("openai", 404, "unknown_route",
                              "musique non configurée ([music].model)")
    return None


async def _closed() -> Response | None:
    if not await music.available():
        return error_response("openai", 404, "unknown_route",
                              "génération de musique indisponible ([music].model)")
    return None


def _refused(exc: music.MusicError) -> Response:
    return error_response("openai", exc.status, "invalid_request_error", str(exc))


@router.get("/ui/music")
async def ui_music(request: Request):
    if (off := _unset()) is not None:
        return off
    owner = ui_client(request)
    job = music.current(owner)
    tracks = await asyncio.to_thread(library.list_all, owner)
    return {"limits": music.limits(), "job": job.view() if job else None,
            "tracks": tracks, "used": sum(t["size"] for t in tracks)}


@router.post("/ui/music/jobs")
async def ui_music_start(request: Request):
    if (off := await _closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    try:
        raw, refused = await _body(request)
        if refused is not None:
            return refused
        job = await music.start(ui_client(request), parse_json(raw))
    except music.MusicError as exc:
        return _refused(exc)
    return JSONResponse(job.view(), status_code=202)


@router.post("/ui/music/score")
async def ui_music_score(request: Request):
    if (off := _unset()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    raw, refused = await _body(request)
    if refused is not None:
        return refused
    try:
        return await asyncio.to_thread(music.checked, parse_json(raw))
    except music.MusicError as exc:
        return _refused(exc)


@router.get("/ui/music/jobs/current")
async def ui_music_job(request: Request):
    if (off := _unset()) is not None:
        return off
    job = music.current(ui_client(request))
    return {"job": job.view() if job else None}


@router.delete("/ui/music/jobs/current")
async def ui_music_cancel(request: Request):
    if (off := _unset()) is not None:
        return off
    job = music.cancel(ui_client(request))
    if job is None:
        return error_response("openai", 404, "not_found", "aucune génération en cours")
    return {"id": job.id, "cancelled": True}


def _part(header: str, size: int) -> tuple[int, int] | None:
    """La partie demandée par un `Range` d'une seule plage d'octets →
    (début, fin exclue), vide si elle est hors du morceau ; None : le
    morceau entier (pas de Range, ou d'une autre forme)."""
    m = re.fullmatch(r"bytes=(\d{1,15})?-(\d{1,15})?", header.strip())
    if m is None or m.group(0) == "bytes=-":
        return None
    first, last = m.groups()
    if first is None:       # les N derniers octets
        return max(size - int(last), 0), size
    if last is not None and int(last) < int(first):
        return None
    return int(first), size if last is None else min(int(last) + 1, size)


@router.get("/ui/music/tracks/{tid}/audio")
async def ui_music_audio(request: Request, tid: str):
    if (off := _unset()) is not None:
        return off
    got = await asyncio.to_thread(library.audio, ui_client(request), tid)
    if got is None:
        return error_response("openai", 404, "not_found", "morceau inconnu")
    title, mp3 = got
    name = files.safe_name(title + ".mp3")
    # Un morceau ne change pas sous son identifiant ; il n'est servi qu'au
    # compte qui l'a, sous son seul type (served_headers : nosniff, bac à
    # sable), en ligne pour le lecteur, en pièce jointe pour le télécharger.
    headers = files.served_headers(name, "audio/mpeg",
                                   request.query_params.get("download") != "1")
    headers["Cache-Control"] = "private, max-age=86400"
    # Sans parties, un navigateur lit le morceau mais ne s'y déplace pas.
    headers["Accept-Ranges"] = "bytes"
    part = _part(request.headers.get("range", ""), len(mp3))
    if part is None:
        return Response(mp3, media_type="audio/mpeg", headers=headers)
    start, end = part
    if start >= end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{len(mp3)}"})
    headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(mp3)}"
    return Response(mp3[start:end], 206, media_type="audio/mpeg", headers=headers)


@router.delete("/ui/music/tracks/{tid}")
async def ui_music_delete(request: Request, tid: str):
    if (off := _unset()) is not None:
        return off
    n, bad = await run(library.delete, ui_client(request), tid)
    if bad is not None:
        return bad
    return {"id": tid, "deleted": bool(n)}
