"""
L'onglet MCP de la page (Configuration → MCP) : les serveurs MCP du compte
connecté et ceux du proxy. Jamais une clé, un jeton ni la valeur d'un
en-tête : la page n'en voit que les noms. Écritures en JSON (json_only).

  GET    /ui/mcp                       {personal: {enabled, max, servers},
                                       shared, admin, can_share, base}
  POST   /ui/mcp/probe                 l'assistant : {url, auth?, header?,
                                       key?, extra?, name?, id? | shared?}
                                       → {ok, needs_auth, protocol, era,
                                       server_name, tools, error} ; rien
                                       n'est écrit. Avec `id` (un des
                                       siens) ou `shared` (admin) : une clé
                                       ou une valeur d'en-tête laissée vide
                                       prend sa valeur gardée, si l'adresse
                                       garde son origine

  Serveurs personnels ([user_mcp].enabled ; 404 sinon) :
  POST   /ui/mcp/servers               {name, url, header?, key?, extra?}
                                       → {server}, joint aussitôt
  PUT    /ui/mcp/servers/{id}          le modifie (clé ou valeur d'en-tête
                                       vide : gardée, même origine)
  PATCH  /ui/mcp/servers/{id}          {disabled: [outils]}
  DELETE /ui/mcp/servers/{id}          → {id, deleted}

  Serveurs partagés, écrits dans config.toml (admin OIDC), puis rechargés :
  PUT    /ui/mcp/shared/{nom}          {base, url, auth: none | common |
                                       account, header?, key?, extra?,
                                       account_help?, exclude?, enabled?}
  DELETE /ui/mcp/shared/{nom}?base=…

  Jeton du compte pour un partagé à jeton par compte :
  PUT    /ui/mcp/shared/{nom}/token    {token} : posé, puis la liste des
                                       outils demandée avec lui
  PATCH  /ui/mcp/shared/{nom}/token    {disabled: [outils]}
  DELETE /ui/mcp/shared/{nom}/token    → {name, deleted}

Un serveur d'un autre compte n'existe pas : 404, comme un inconnu.
"""

import asyncio
import tomllib
from urllib.parse import urlsplit

from fastapi import APIRouter, Request

from ..access.auth import ui_client
from ..core import config, config_file
from ..core.httputil import error_response, json_only, origin, parse_json
from ..core.settings import log
from ..storage import mcp_servers, mcp_tokens, owned
from ..tools import mcp
from ..tools.mcp import personal
from ..tools.mcp.protocol import NAME, credential, header_name, header_text
from . import config_view
from .conversation_routes import run

router = APIRouter()

AUTHS = ("none", "common", "account")
# Les clés d'un [tools.mcp.<nom>] que l'onglet règle ; les autres
# (prefix, tools, timeout, refresh, max_tools, verify_ssl) restent.
MANAGED = ("url", "enabled", "headers", "per_account", "account_header",
           "account_help", "exclude")
# Les en-têtes qu'un partagé lu dans le fichier montre comme sa clé ; tout
# autre est un en-tête supplémentaire (sa valeur gardée telle quelle).
KEY_HEADERS = ("authorization", "x-api-key")


def _bad(message: str, status: int = 400, code: str = "invalid_request_error"):
    return error_response("openai", status, code, message)


def _closed():
    if not personal.ENABLED:
        return _bad("serveurs MCP des comptes inactifs ([user_mcp].enabled)", 404,
                    "unknown_route")
    return None


def _host(url: str) -> str:
    """L'hôte d'une adresse : ce que la page dit qu'il reçoit (ni chemin,
    ni requête, ni identifiants)."""
    return urlsplit(url).netloc.rpartition("@")[2]


def _tools(server, defs: dict, cut) -> list[dict]:
    return [{"name": remote, "function": server.tools[remote].name,
             "description": d[0], "enabled": remote not in cut}
            for remote, d in defs.items() if remote in server.tools]


# ── ce que la page lit ──────────────────────────────────────────────────

def _personal(row: dict, owner: str) -> dict:
    """Un serveur du compte, sans clé ni valeurs d'en-têtes."""
    server = next((s for s in personal.servers(owner) if s.row == row["id"]), None)
    tools = [] if server is None else _tools(
        server, {r: (t.description,) for r, t in server.tools.items() if t.live},
        set(row["disabled"]))
    error = server.error if server is not None and server.up is False else row["last_error"]
    return {**row, "host": _host(row["url"]), "tools": tools,
            "up": None if server is None else server.up, "last_error": error,
            "protocol": server.version if server is not None and server.era else None}


def _settings(table: dict) -> dict:
    """La table d'un partagé telle que l'assistant la montre à l'admin :
    les noms des en-têtes, jamais leurs valeurs. L'en-tête de la clé :
    `account_header` (jeton par compte), sinon un de KEY_HEADERS ; les
    autres sont des en-têtes supplémentaires."""
    heads = table.get("headers") if isinstance(table.get("headers"), dict) else {}
    if table.get("per_account"):
        header, auth = str(table.get("account_header") or "Authorization"), "account"
        extra = list(heads)
    else:
        header = next((h for k in KEY_HEADERS for h in heads if h.lower() == k), "")
        auth = "common" if header else "none"
        extra = [h for h in heads if h != header]
    return {"url": str(table.get("url") or ""), "auth": auth, "header": header,
            "extra": extra, "account_help": str(table.get("account_help") or ""),
            "exclude": list(table.get("exclude") or []),
            "enabled": table.get("enabled", True) is not False}


def _shared(server, row: dict | None, owner: str, table: dict | None) -> dict:
    """Un serveur de [tools.mcp] pour ce compte ; `table` (l'admin) : ses
    réglages sans secret, pour « Modifier »."""
    entry = {"name": server.name, "configured": True, "host": _host(server.url),
             "enabled": server.enabled, "help": server.account_help,
             "header": server.account_header if server.per_account else "",
             "up": server.up, "last_error": server.error,
             "protocol": server.version if server.era else None}
    if server.per_account:
        entry.update(auth="account", connected=row is not None,
                     tools=_tools(server, server.defs.get(owner, {}) if row else {},
                                  set(row["disabled"]) if row else set()),
                     created=row["created"] if row else None,
                     last_used=row["last_used"] if row else None,
                     last_error=row["last_error"] if row else "")
    else:
        entry.update(auth="common" if any(h.lower() in KEY_HEADERS for h in server.headers)
                     else "none",
                     connected=None,
                     tools=[{"name": t.remote, "function": t.name,
                             "description": t.description, "enabled": True}
                            for t in server.live()])
    if table is not None:
        entry["settings"] = _settings(table)
    return entry


def _tables(raw: dict) -> dict:
    """Les [tools.mcp.<nom>] d'un fichier lu."""
    tools = raw.get("tools") if isinstance(raw.get("tools"), dict) else {}
    found = tools.get("mcp") if isinstance(tools.get("mcp"), dict) else {}
    return {k: v for k, v in found.items() if isinstance(v, dict)}


def _file_tables() -> dict:
    try:
        return _tables(config_view.raw())
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        return {}


@router.get("/ui/mcp")
async def ui_mcp(request: Request):
    owner = ui_client(request)
    admin = config_view.forbidden(request) is None
    can_share = config_view.writable(request)

    def read():
        rows = mcp_servers.listing(owner) if personal.ENABLED else []
        tokens = {r["server"]: r for r in mcp_tokens.listing(owner)}
        tables = _file_tables() if admin else {}
        base = ""
        if can_share:
            try:
                base = config_file.read()[1]
            except config_file.Absent:
                pass
        return rows, tokens, tables, base
    rows, tokens, tables, base = await asyncio.to_thread(read)
    shared = [_shared(s, tokens.get(s.name), owner, tables.get(s.name))
              for s in mcp.SERVERS]
    # Un jeton gardé pour un serveur que la configuration a retiré : le
    # compte peut encore le retirer.
    names = {s.name for s in mcp.SERVERS}
    shared += [{"name": n, "configured": False, "auth": "account", "connected": True,
                "host": "", "enabled": False, "help": "", "header": "", "tools": [],
                "up": None, "protocol": None, "last_error": row["last_error"],
                "created": row["created"], "last_used": row["last_used"]}
               for n, row in tokens.items() if n not in names]
    return {"personal": {"enabled": personal.ENABLED, "max": mcp_servers.MAX_PER_USER,
                         "servers": [_personal(r, owner) for r in rows]},
            "shared": shared, "admin": admin, "can_share": can_share, "base": base}


# ── ce que l'assistant envoie ──────────────────────────────────────────

def _table(body: dict, kept: dict) -> tuple[dict, str | None]:
    """(table [tools.mcp.<nom>], jeton d'essai) d'un corps de l'assistant.
    `kept` : {url, header, key | value, extra} gardés (un serveur déjà
    enregistré : `key`, la clé seule ; `value`, la valeur de l'en-tête
    telle qu'écrite) — une clé ou une valeur d'en-tête vide les reprend si
    l'adresse garde son origine, sinon elle est refusée. ValueError,
    OwnedError."""
    url = owned.http_url(str(body.get("url") or "").strip(), "l'adresse du serveur, une URL")
    same = bool(kept.get("url")) and origin(kept["url"]) == origin(url)
    auth = body.get("auth") or ("common" if body.get("header") else "none")
    if auth not in AUTHS:
        raise ValueError("`auth` : " + ", ".join(AUTHS))
    header = str(body.get("header") or "").strip()
    header = header_name(header) if header else ("Authorization" if auth != "none" else "")
    extra = body.get("extra") or {}
    if not isinstance(extra, dict) or len(extra) > mcp_servers.MAX_EXTRA:
        raise ValueError(f"`extra` : au plus {mcp_servers.MAX_EXTRA} en-têtes {{nom: valeur}}")
    olds = {k.lower(): v for k, v in (kept.get("extra") or {}).items()}
    heads, seen = {}, {header.lower()} if auth != "none" else set()
    for name, value in extra.items():
        name = header_name(str(name).strip())
        if name.lower() in seen:
            raise ValueError(f"en-tête « {name} » en double")
        seen.add(name.lower())
        if value not in (None, ""):
            heads[name] = header_text(value)
        elif same and name.lower() in olds:
            heads[name] = olds[name.lower()]
        else:
            raise ValueError(f"l'en-tête « {name} » : une valeur est attendue")
    key = str(body.get("key") or "").strip()
    table = {"url": url, "headers": heads}
    if auth == "account":
        table.update(per_account=True, account_header=header)
        return table, mcp_tokens.clean(key, header) if key else None
    if auth == "common":
        if key:
            value = credential(header, mcp_tokens.clean(key, header))
        elif same and str(kept.get("header") or "").lower() == header.lower() \
                and (kept.get("value") or kept.get("key")):
            # Gardée telle qu'enregistrée : « Basic … », un ${VAR}…
            value = kept.get("value") or credential(header, kept["key"])
        else:
            raise ValueError("une clé est attendue (ou aucune méthode de connexion)")
        table["headers"] = {**heads, header: value}
    return table, None


def _kept_shared(table: dict) -> dict:
    """Les valeurs gardées d'un partagé, telles qu'écrites (un ${VAR}
    reste un renvoi) : celle de l'en-tête de sa clé, et des autres."""
    settings = _settings(table)
    heads = dict(table.get("headers") or {})
    value = next((str(v) for k, v in heads.items()
                  if k.lower() == settings["header"].lower()), "") \
        if settings["auth"] == "common" else ""
    return {"url": settings["url"], "header": settings["header"], "value": value,
            "extra": {k: v for k, v in heads.items() if k in settings["extra"]}}


@router.post("/ui/mcp/probe")
async def ui_mcp_probe(request: Request):
    if (bad := json_only(request)) is not None:
        return bad
    owner = ui_client(request)
    admin = config_view.forbidden(request) is None
    body = parse_json(await request.body())
    if not isinstance(body, dict):
        return _bad('corps attendu : {"url": "…", …}')
    shared, sid = body.get("shared"), body.get("id")
    if shared is not None and not admin:
        return _bad("réservé aux admins", 403, "forbidden")
    if not admin and (bad := _closed()) is not None:
        return bad

    def kept() -> dict:
        if sid is not None:
            row = mcp_servers.secret(owner, str(sid))
            if row is None:
                raise owned.OwnedError("serveur MCP inconnu", 404)
            return row
        if shared is not None:
            table = _file_tables().get(str(shared))
            if table is None:
                raise owned.OwnedError("serveur MCP partagé inconnu", 404)
            # Ses ${VAR} : la valeur de l'environnement — seulement pour ce
            # qui est déjà écrit pour CE serveur.
            return config.expand(_kept_shared(table))
        return {}
    try:
        table, token = _table(body, await asyncio.to_thread(kept))
        # Le nom des messages d'erreur : celui saisi, s'il est valide.
        name = str(body.get("name") or "").strip()
        server = mcp.Server(name if NAME.fullmatch(name) else "essai", table,
                            common=personal.common())
    except owned.OwnedError as exc:
        return _bad(str(exc), exc.status)
    except (ValueError, SystemExit) as exc:
        return _bad(str(exc))
    if server.per_account and token is None:
        # Sans jeton : l'essai dit seulement si le serveur répond, et s'il
        # demande une clé.
        server.per_account = False
    # L'essai part vers une adresse donnée par la page, peut-être avec des
    # secrets gardés : il laisse une trace, comme un enregistrement.
    log.info("MCP : essai de %s par %s", _host(server.url), owner)
    return await server.probe(token)


# ── serveurs personnels ─────────────────────────────────────────────────

def _reserved() -> frozenset:
    return frozenset(s.name for s in mcp.SERVERS)


async def _answer(owner: str, row: dict) -> dict:
    await personal.sync(owner)
    return {"server": _personal(await asyncio.to_thread(mcp_servers.get, owner, row["id"]),
                                owner)}


@router.post("/ui/mcp/servers")
async def ui_mcp_create(request: Request):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    owner = ui_client(request)
    row, bad = await run(mcp_servers.create, owner, parse_json(await request.body()),
                         _reserved())
    return bad if bad is not None else await _answer(owner, row)


@router.put("/ui/mcp/servers/{sid}")
async def ui_mcp_update(request: Request, sid: str):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    owner = ui_client(request)
    row, bad = await run(mcp_servers.update, owner, sid, parse_json(await request.body()),
                         _reserved())
    return bad if bad is not None else await _answer(owner, row)


@router.patch("/ui/mcp/servers/{sid}")
async def ui_mcp_cut(request: Request, sid: str):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    owner = ui_client(request)
    body = parse_json(await request.body())
    row, bad = await run(mcp_servers.set_disabled, owner, sid,
                         body.get("disabled") if isinstance(body, dict) else None)
    return bad if bad is not None else await _answer(owner, row)


@router.delete("/ui/mcp/servers/{sid}")
async def ui_mcp_remove(request: Request, sid: str):
    if (bad := _closed()) is not None:
        return bad
    owner = ui_client(request)
    n, bad = await run(mcp_servers.delete, owner, sid)
    if bad is not None:
        return bad
    if not n:
        # Celui d'un autre compte : comme un inconnu.
        return _bad("serveur MCP inconnu", 404, "not_found")
    await personal.sync(owner)
    return {"id": sid, "deleted": True}


# ── serveurs partagés (config.toml) ─────────────────────────────────────

def _changes(name: str, body: dict):
    """changes(fichier) pour config_view.commit : la table [tools.mcp.<nom>]
    que l'assistant règle ; ses autres clés restent."""
    def changes(current: dict):
        old = _tables(current).get(name) or {}
        try:
            table, token = _table(body, _kept_shared(old) if old else {})
        except (ValueError, owned.OwnedError) as exc:
            raise config_file.Invalid(str(exc)) from None
        if token is not None:
            raise config_file.Invalid("pas de clé commune avec « chaque compte branche "
                                      "sa clé »")
        if table.get("per_account") and body.get("account_help"):
            table["account_help"] = str(body["account_help"])[:500]
        exclude = body.get("exclude") or []
        if not isinstance(exclude, list) or not all(isinstance(x, str) for x in exclude):
            raise config_file.Invalid("`exclude` : une liste de noms d'outils")
        if exclude:
            table["exclude"] = sorted(set(exclude))
        if body.get("enabled") is False:
            table["enabled"] = False
        try:
            mcp.Server(name, {**{k: v for k, v in old.items() if k not in MANAGED}, **table})
        except SystemExit as exc:
            raise config_file.Invalid(str(exc)) from None
        path = ("tools", "mcp", name)
        sets = {path + (k,): v for k, v in table.items() if k != "headers"}
        sets.update({path + ("headers", h): v for h, v in table["headers"].items()})
        return sets, [path + (k,) for k in MANAGED if k in old]
    return changes


@router.put("/ui/mcp/shared/{name}")
async def ui_mcp_share(request: Request, name: str):
    if (bad := config_view.write_forbidden(request) or json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    if not isinstance(body, dict) or not isinstance(body.get("base"), str):
        return _bad('corps attendu : {"base": "…", "url": "…", …}')
    if not NAME.fullmatch(name):
        return _bad("nom : 1 à 32 caractères parmi lettres, chiffres, « _ » et « - »")
    result, bad = await config_view.commit(_changes(name, body), body["base"])
    if bad is not None:
        return bad
    log.info("MCP %s : écrit depuis la page par %s", name, ui_client(request))
    return result


@router.delete("/ui/mcp/shared/{name}")
async def ui_mcp_unshare(request: Request, name: str):
    if (bad := config_view.write_forbidden(request)) is not None:
        return bad
    base = request.query_params.get("base")
    if not base:
        return _bad("`base` attendu (l'empreinte du fichier lu)")

    def changes(current: dict):
        if name not in _tables(current):
            raise config_file.Invalid(f"[tools.mcp.{name}] n'est pas dans le fichier")
        return {}, [("tools", "mcp", name)]
    result, bad = await config_view.commit(changes, base)
    if bad is not None:
        return bad
    log.info("MCP %s : retiré depuis la page par %s", name, ui_client(request))
    return result


# ── jeton du compte pour un partagé à jeton par compte ─────────────────

def _per_account(name: str):
    server = mcp.find(name)
    return server if server is not None and server.per_account else None


def _unknown(name: str):
    return _bad(f"serveur MCP «{name}» inconnu, ou sans jeton par compte "
                f"([tools.mcp.{name}].per_account)", 404, "unknown_route")


async def _token_answer(owner: str, server) -> dict:
    rows = {r["server"]: r for r in await asyncio.to_thread(mcp_tokens.listing, owner)}
    return {"server": _shared(server, rows.get(server.name), owner, None)}


@router.put("/ui/mcp/shared/{name}/token")
async def ui_mcp_connect(request: Request, name: str):
    if (bad := json_only(request)) is not None:
        return bad
    if (server := _per_account(name)) is None:
        return _unknown(name)
    owner = ui_client(request)
    body = parse_json(await request.body())

    def put(owner, body):
        if not isinstance(body, dict):
            raise mcp_tokens.TokenError('corps attendu : {"token": "…"}')
        return mcp_tokens.put(owner, name, mcp_tokens.clean(body.get("token"),
                                                            server.account_header))
    row, bad = await run(put, owner, body)
    if bad is not None:
        return bad
    if server.enabled:
        await server.connect(owner, frozenset(row["disabled"]))
    return await _token_answer(owner, server)


@router.patch("/ui/mcp/shared/{name}/token")
async def ui_mcp_token_tools(request: Request, name: str):
    if (bad := json_only(request)) is not None:
        return bad
    if (server := _per_account(name)) is None:
        return _unknown(name)
    owner = ui_client(request)
    body = parse_json(await request.body())
    row, bad = await run(mcp_tokens.set_disabled, owner, name,
                         body.get("disabled") if isinstance(body, dict) else None)
    if bad is not None:
        return bad
    server.cut(owner, frozenset(row["disabled"]))
    return await _token_answer(owner, server)


@router.delete("/ui/mcp/shared/{name}/token")
async def ui_mcp_token_delete(request: Request, name: str):
    owner = ui_client(request)
    n, bad = await run(mcp_tokens.delete, owner, name)
    if bad is not None:
        return bad
    if (server := _per_account(name)) is not None:
        await server.forget(owner)
    return {"name": name, "deleted": bool(n)}
