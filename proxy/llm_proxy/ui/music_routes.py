"""
Les routes de l'onglet MUSIQUE (ui/music.py, storage/music.py), sous /ui
pour la session : toujours le compte connecté. Sans [music].model, toutes
répondent 404. La génération et les aides exigent en plus que le backend
liste le modèle (`available`) ; la bibliothèque (liste, écoute,
suppression) reste ouverte quand il ne répond pas. Les écritures qui
dépensent exigent un corps JSON (json_only) : une page tierce ne peut pas
les déclencher.

  GET    /ui/music                     bornes, génération en cours, bibliothèque
  POST   /ui/music/assist/{kind}       lyrics | style : {idea, prompt?, lyrics?,
                                       duration?} → {text}
  POST   /ui/music/jobs                {prompt, idea?, lyrics?, duration?,
                                       seed?} → 202, la génération
  GET    /ui/music/jobs/current        la génération du compte (ou null)
  DELETE /ui/music/jobs/current        l'annule
  GET    /ui/music/tracks/{id}/audio   le MP3 (?download=1 : en pièce jointe)
  DELETE /ui/music/tracks/{id}         le supprime
"""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from ..access.auth import ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..storage import files, music as library
from . import music
from .conversation_routes import run

router = APIRouter()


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


@router.post("/ui/music/assist/{kind}")
async def ui_music_assist(request: Request, kind: str):
    if (off := await _closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    try:
        return {"text": await music.assist(kind, parse_json(await request.body()))}
    except music.MusicError as exc:
        return _refused(exc)


@router.post("/ui/music/jobs")
async def ui_music_start(request: Request):
    if (off := await _closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    try:
        job = await music.start(ui_client(request), parse_json(await request.body()))
    except music.MusicError as exc:
        return _refused(exc)
    return JSONResponse(job.view(), status_code=202)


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
    return Response(mp3, media_type="audio/mpeg", headers=headers)


@router.delete("/ui/music/tracks/{tid}")
async def ui_music_delete(request: Request, tid: str):
    if (off := _unset()) is not None:
        return off
    n, bad = await run(library.delete, ui_client(request), tid)
    if bad is not None:
        return bad
    return {"id": tid, "deleted": bool(n)}
