"""
Les JETONS du compte connecté pour les serveurs MCP à jeton par compte
([tools.mcp.<serveur>] `per_account = true`), pour la page
(Configuration → MCP). Jamais ceux d'un autre compte ; le jeton n'est
jamais rendu. Écritures en JSON (json_only).

  GET    /ui/mcp                  {servers} : chaque serveur à jeton par
                                  compte, et ceux que la configuration a
                                  retirés où le compte a encore un jeton
                                  (`configured: false`)
  PUT    /ui/mcp/{serveur}        {token} : pose ou remplace le jeton, puis
                                  demande la liste des outils avec lui →
                                  le serveur, `last_error` dit l'échec
  PATCH  /ui/mcp/{serveur}        {disabled: [outils]} : ceux que le compte
                                  coupe pour lui
  DELETE /ui/mcp/{serveur}        retire le jeton → {deleted}
  POST   /ui/mcp/test             l'admin essaie un serveur avant de
                                  l'enregistrer (Configuration → Proxy) :
                                  {name, server: sa table, token?} → la
                                  liste de ses outils, ou l'erreur ; rien
                                  n'est écrit ni publié

404 : aucun serveur à jeton par compte ni jeton du compte ; un serveur
inconnu, ou pas à jeton par compte.
"""

import asyncio
import tomllib

from fastapi import APIRouter, Request

from ..access.auth import ui_client
from ..core import config, config_file
from ..core.settings import log
from ..core.httputil import error_response, json_only, parse_json
from ..storage import mcp_tokens
from ..tools import mcp
from . import config_view
from .conversation_routes import run

router = APIRouter()


def _unknown(name: str):
    return error_response("openai", 404, "unknown_route",
                          f"serveur MCP «{name}» inconnu, ou sans jeton par compte "
                          f"([tools.mcp.{name}].per_account)")


def _entry(server, row: dict | None, owner: str) -> dict:
    """Ce que la page montre d'un serveur pour ce compte : jamais le
    jeton, ni l'URL de l'admin, ni ce qu'un autre compte voit."""
    if server is None:
        return {"name": row["server"], "configured": False, "connected": True,
                "help": "", "header": "", "enabled": False, "tools": [],
                **{k: row[k] for k in ("created", "last_used", "last_error")}}
    defs = server.defs.get(owner, {}) if row else {}
    cut = set(row["disabled"]) if row else set()
    tools = [{"name": remote, "function": server.tools[remote].name,
              "description": d[0], "enabled": remote not in cut}
             for remote, d in defs.items() if remote in server.tools]
    return {"name": server.name, "configured": True, "connected": row is not None,
            "help": server.account_help, "header": server.account_header,
            "enabled": server.enabled, "tools": tools,
            "created": row["created"] if row else None,
            "last_used": row["last_used"] if row else None,
            "last_error": row["last_error"] if row else ""}


async def _rows(owner: str) -> dict[str, dict]:
    return {r["server"]: r for r in await asyncio.to_thread(mcp_tokens.listing, owner)}


async def listing(owner: str) -> list[dict]:
    """Les serveurs du compte, pour la page."""
    rows = await _rows(owner)
    servers = mcp.accounts()
    names = {s.name for s in servers}
    return [_entry(s, rows.get(s.name), owner) for s in servers] + \
        [_entry(None, row, owner) for name, row in rows.items() if name not in names]


@router.get("/ui/mcp")
async def ui_mcp(request: Request):
    found = await listing(ui_client(request))
    if not found:
        return error_response("openai", 404, "unknown_route",
                              "aucun serveur MCP à jeton par compte "
                              "([tools.mcp.<serveur>].per_account)")
    return {"servers": found}


async def _one(owner: str, name: str) -> dict:
    return next(e for e in await listing(owner) if e["name"] == name)


@router.post("/ui/mcp/test")
async def ui_mcp_test(request: Request):
    if (bad := config_view.write_forbidden(request)) is not None:
        return bad
    if (bad := json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    table = body.get("server") if isinstance(body, dict) else None
    name = body.get("name") if isinstance(body, dict) else None
    token = body.get("token") if isinstance(body, dict) else None
    if not isinstance(table, dict) or not isinstance(name, str) \
            or not (token is None or isinstance(token, str)):
        return error_response("openai", 400, "invalid_request_error",
                              'corps attendu : {"name": "…", "server": {…}, "token"?: "…"}')
    try:
        raw = await asyncio.to_thread(config_view.raw)
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        raw = {}
    try:
        # Un secret déjà écrit revient masqué : sa valeur du fichier ; un
        # ${VAR}, celle de l'environnement — ce que le proxy enverra.
        table = config.expand(config_file.unmask(table, raw))
        common = {k: v for k, v in (config.get("tools.mcp") or {}).items()
                  if not isinstance(v, dict)}
        server = mcp.Server(name or "essai", table, common=common)
        if token is not None and server.per_account:
            token = mcp_tokens.clean(token, server.account_header)
    except config_file.Invalid as exc:
        return error_response("openai", 400, "invalid_config", str(exc))
    except mcp_tokens.TokenError as exc:
        return error_response("openai", 400, "invalid_request_error", str(exc))
    except SystemExit as exc:
        return error_response("openai", 400, "invalid_config", str(exc))
    # L'essai part avec les secrets de l'environnement vers une URL donnée
    # par la page : il laisse une trace, comme un enregistrement.
    log.info("MCP : essai de %s (%s) par %s", server.name, server.where, ui_client(request))
    return await server.probe(token)


@router.put("/ui/mcp/{name}")
async def ui_mcp_connect(request: Request, name: str):
    if (bad := json_only(request)) is not None:
        return bad
    server = mcp.find(name)
    if server is None or not server.per_account:
        return _unknown(name)
    owner = ui_client(request)
    body = parse_json(await request.body())

    def put(owner, body):
        if not isinstance(body, dict):
            raise mcp_tokens.TokenError("corps attendu : {\"token\": \"…\"}")
        return mcp_tokens.put(owner, name, mcp_tokens.clean(body.get("token"),
                                                            server.account_header))
    row, bad = await run(put, owner, body)
    if bad is not None:
        return bad
    if server.enabled:
        await server.connect(owner, frozenset(row["disabled"]))
    return {"server": await _one(owner, name)}


@router.patch("/ui/mcp/{name}")
async def ui_mcp_tools(request: Request, name: str):
    if (bad := json_only(request)) is not None:
        return bad
    server = mcp.find(name)
    if server is None or not server.per_account:
        return _unknown(name)
    owner = ui_client(request)
    body = parse_json(await request.body())
    row, bad = await run(mcp_tokens.set_disabled, owner, name,
                         body.get("disabled") if isinstance(body, dict) else None)
    if bad is not None:
        return bad
    server.cut(owner, frozenset(row["disabled"]))
    return {"server": await _one(owner, name)}


@router.delete("/ui/mcp/{name}")
async def ui_mcp_delete(request: Request, name: str):
    owner = ui_client(request)
    n, bad = await run(mcp_tokens.delete, owner, name)
    if bad is not None:
        return bad
    server = mcp.find(name)
    if server is not None and server.per_account:
        await server.forget(owner)
    return {"name": name, "deleted": bool(n)}
