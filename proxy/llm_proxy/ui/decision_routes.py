"""
Les routes de l'onglet DÉCISION, sous /ui pour la session : un état et des
questions typées, posés à un modèle de décision (/v1/systemone).

  GET  /ui/decision   {models} : les modèles de décision que voit le compte
                      (aucun : pas d'onglet)
  POST /ui/decision   {model, state, questions, images?} : /v1/systemone,
                      relayé tel quel et compté à la clé connectée
"""

from fastapi import APIRouter, Request

from ..core.httputil import json_only
from ..surfaces.endpoints import forward_post
from ..upstream import catalog

router = APIRouter()


@router.get("/ui/decision")
async def ui_decision_models(request: Request):
    entries = await catalog.merged_models(request) or []
    return {"models": [e["id"] for e in entries if catalog.decides(e)]}


@router.post("/ui/decision")
async def ui_decision(request: Request):
    if (bad := json_only(request)) is not None:
        return bad
    return await forward_post(request, "/v1/systemone", "openai")
