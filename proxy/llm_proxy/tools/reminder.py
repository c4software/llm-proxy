"""
`reminder` : le modèle programme une TÂCHE que le proxy mènera plus tard,
sans navigateur — une fois (dans N minutes, à une date) ou selon un cron
(storage/reminders.py ; le déclenchement : ui/reminder_turn.py). Comme
Claude : chaque déclenchement est un nouveau tour DANS la conversation de
la page où il a été créé (settings.CONVERSATION, l'en-tête de la page),
qui voit tout son historique (ui/chat_history.py) ; ou, `conversation:
"new"` ou hors du chat de la page, dans une conversation à lui, avec la
seule consigne. Sa réponse part aussi au webhook sortant nommé.

  create  {name, prompt, delay_minutes | at | cron, timezone?, conversation?,
           tools?, webhook?}
  list    {}
  delete  {name}

Ce qu'un rappel pourra faire est FIGÉ à sa création : le modèle de la
conversation, les droits d'outils de la clé, et `tools` s'il est donné
(sinon : ceux de sa conversation d'origine au passage, aucun dans la
sienne) ; tout est revérifié à chaque déclenchement. Refusé : sur un proxy
ouvert (sans compte, tous les clients partageraient leurs rappels), en
incognito, et dans un tour mené par le proxy sans navigateur (HEADLESS : un
webhook entrant, un rappel) — un tiers qui écrit à un entrant, ou une page
lue pendant un rappel, ne touche pas aux rappels.

Le client est `call.client`, jamais un argument : un compte ne voit que
ses rappels. Offert aux clients de l'API comme à la page.
"""

import asyncio
import contextvars
import datetime as dt
import json

from .. import prompts
from ..access import accounts, fairshare
from ..access.auth import auth_required
from ..core import config, cron
from ..core.settings import CONVERSATION, INCOGNITO
from ..storage import reminders, stats
from . import webhook
from .contract import Call, Result, Tool, ToolError, ToolName

ENABLED = config.flag("tools.reminder.enabled", False)
UI_CHAT = config.flag("ui.chat", False)
NAME = ToolName.REMINDER
COMMANDS = ("create", "list", "delete")
# Vrai pendant un tour mené par le proxy sans navigateur (webhook_turn.complete :
# un webhook entrant, un rappel) : l'outil y refuse toute commande.
HEADLESS: contextvars.ContextVar[bool] = contextvars.ContextVar("headless_turn", default=False)


def local_time(ts: float | None, tz: str) -> str:
    """« 2026-12-05 09:00 Europe/Paris » (l'heure UTC si le fuseau a disparu)."""
    if not ts:
        return "never"
    try:
        zone = cron.zone(tz)
    except cron.CronError:            # un fuseau disparu du système : l'heure UTC
        zone, tz = dt.UTC, "UTC"
    return dt.datetime.fromtimestamp(ts, zone).strftime("%Y-%m-%d %H:%M") + f" {tz}"


def describe(r: dict) -> str:
    """Une ligne pour le modèle."""
    rule = f"cron {r['cron']!r}" if r["cron"] else "once"
    state = f"next {local_time(r['next'], r['tz'])}" if r["next"] else "paused"
    if not r["next"] and not r["cron"]:
        state = "done"
    out = f"{json.dumps(r['name'], ensure_ascii=False)}: {rule}, {state}"
    if r["last_error"]:
        out += f", last error: {r['last_error']}"
    return out


def _types() -> set[str]:
    """Les types d'outils qu'un passage pourra déclarer : ceux que
    déclarerait le chat de la page (les groupes actifs, permis à la clé de
    la requête, webhook_turn.declarable), sauf lui-même."""
    # ui importe tools : ici, à l'appel.
    from ..ui.dashboard import chat_tool_groups
    from ..ui.webhook_turn import declarable
    return set(declarable([g["type"] for g in chat_tool_groups()])) - {NAME}


def replies(rights: frozenset | None) -> bool:
    """Un rappel peut-il envoyer sa réponse à un sortant ? L'outil `webhook`
    actif et permis par ces droits — à la création comme à chaque passage."""
    from . import granted             # le paquet importe ce module
    return webhook.TOOL.enabled and granted(webhook.TOOL, rights)


def _create(owner: str, args: dict, call: Call) -> str:
    tz = str(args.get("timezone") or reminders.TIMEZONE)
    fields = {"name": args.get("name"), "prompt": args.get("prompt"), "model": call.model,
              "tz": tz, "account": fairshare.ACCOUNT.get(),
              "api_key_id": stats.CLIENT.get() or owner}
    rights = accounts.GRANTED.get()
    fields["rights"] = None if rights is None else sorted(rights)
    where = args.get("conversation") or "current"
    if where not in ("current", "new"):
        raise ToolError("invalid_input", "`conversation` must be \"current\" or \"new\".")
    # La conversation de la page d'où vient l'appel (l'en-tête de la page) ;
    # pas encore enregistrée au premier tour : vérifiée au passage, sous ce
    # compte (ui/reminder_turn.py).
    fields["origin"] = CONVERSATION.get() if where == "current" else ""
    tools = args.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise ToolError("invalid_input", "`tools` must be a list of tool types.")
        allowed = _types()
        if refused := [t for t in tools if t not in allowed]:
            raise ToolError("invalid_input", (
                f"tools not available to a reminder: {', '.join(map(str, refused))}; "
                f"available: {', '.join(sorted(allowed)) or 'none'}."))
    # Sans `tools` : ceux de sa conversation d'origine au passage, aucun
    # dans une conversation à lui.
    fields["tools"] = tools if tools is not None or fields["origin"] else []
    wanted = str(args.get("webhook") or "").strip()
    if wanted and not replies(rights):
        raise ToolError("invalid_input", "`webhook`: the webhook tool is not available here.")
    fields["reply"] = webhook.exposed(owner, wanted)["id"] if wanted else ""
    # Toutes les échéances données : reminders.schedule en refuse plus d'une.
    fields["cron"] = args.get("cron")
    if args.get("at"):
        try:
            local = dt.datetime.fromisoformat(str(args["at"]))
            zone = cron.zone(tz)
        except (ValueError, cron.CronError) as exc:
            raise ToolError("invalid_input", f"`at`, `timezone`: {exc}.")
        fields["at"] = (local if local.tzinfo else local.replace(tzinfo=zone)).timestamp()
    if args.get("delay_minutes") is not None:
        try:
            fields["delay"] = float(args["delay_minutes"]) * 60
        except (TypeError, ValueError):
            raise ToolError("invalid_input", "`delay_minutes` must be a number.")
    try:
        r = reminders.create(owner, fields)
    except reminders.ReminderError as exc:
        raise ToolError("invalid_input", f"{exc}.")
    then = f" then {r['cron']!r} until {local_time(r['expires'], r['tz'])}" if r["cron"] else ""
    where = ("in this conversation, with its history" if r["origin"] else
             "in a conversation of its own, without this conversation's history")
    return (f"Reminder {json.dumps(r['name'], ensure_ascii=False)} scheduled: first run "
            f"{local_time(r['next'], r['tz'])}{then}. Each run happens {where}"
            + (f"; its answer also goes to the webhook {args['webhook']!r}" if fields["reply"]
               else "") + ".")


def _list(owner: str, args: dict, call: Call) -> str:
    found = reminders.list_for(owner)
    return "\n".join(describe(r) for r in found) if found else "No reminder."


def _delete(owner: str, args: dict, call: Call) -> str:
    wanted = str(args.get("name") or "").strip()
    found = next((r for r in reminders.list_for(owner)
                  if r["name"].casefold() == wanted.casefold()), None)
    if found is None:
        raise ToolError("invalid_input", f"no reminder named {wanted!r}.")
    reminders.delete(owner, found["id"])
    return f"Reminder {json.dumps(found['name'], ensure_ascii=False)} deleted."


_RUN = {"create": _create, "list": _list, "delete": _delete}


def execute(owner: str, args: dict, call: Call) -> str:
    """La commande, BLOQUANTE (SQLite) : à appeler dans un fil qui a le
    contexte de la requête (asyncio.to_thread). Lève ToolError."""
    command = _RUN.get(args.get("command"))
    if command is None:
        raise ToolError("invalid_input", (
            f"unknown command {args.get('command')!r}; one of {', '.join(COMMANDS)}."))
    # Toutes les commandes : lister ou supprimer les rappels du compte n'est
    # pas plus permis qu'en créer à un tiers qui écrit à un webhook entrant.
    if not auth_required():
        raise ToolError("unavailable", "reminders need accounts or API keys on this proxy.")
    if INCOGNITO.get():
        raise ToolError("unavailable", "no reminder in an incognito conversation.")
    if HEADLESS.get():
        raise ToolError("unavailable", (
            "reminders can only be used from the user's own conversation, "
            "not from a webhook or a reminder run."))
    if command is _create and not call.model:
        raise ToolError("unavailable", "no model to run the reminder with.")
    return command(owner, args, call)


class ReminderTool(Tool):
    name = NAME

    @property
    def enabled(self) -> bool:
        return ENABLED and UI_CHAT

    def prompt(self, present) -> str:
        return prompts.text("reminder.description", max_per_user=reminders.MAX_PER_USER,
                            expire_days=reminders.EXPIRE_DAYS)

    def parameters(self, present) -> dict:
        return prompts.resolve({
            "type": "object",
            "properties": {
                "command": {"type": "string", "enum": list(COMMANDS)},
                "name": {"type": "string", "description": prompts.ref("reminder.param.name")},
                "prompt": {"type": "string", "description": prompts.ref("reminder.param.prompt")},
                "delay_minutes": {"type": "number",
                                  "description": prompts.ref("reminder.param.delay_minutes")},
                "at": {"type": "string", "description": prompts.ref("reminder.param.at")},
                "cron": {"type": "string", "description": prompts.ref("reminder.param.cron")},
                "timezone": {"type": "string", "description": prompts.ref("reminder.param.timezone")},
                "conversation": {"type": "string", "enum": ["current", "new"],
                                 "description": prompts.ref("reminder.param.conversation")},
                "tools": {"type": "array", "items": {"type": "string"},
                          "description": prompts.ref("reminder.param.tools")},
                "webhook": {"type": "string", "description": prompts.ref("reminder.param.webhook")},
            },
            "required": ["command"],
        }, min_interval=reminders.MIN_INTERVAL, expire_days=reminders.EXPIRE_DAYS)

    def summary(self, args: dict, result: Result | None = None) -> dict:
        return {"type": NAME, "command": str(args.get("command") or ""),
                "name": str(args.get("name") or "")}

    async def run(self, args: dict, call: Call) -> Result:
        # to_thread emporte le contexte de la requête (GRANTED, INCOGNITO, HEADLESS…).
        return Result(await asyncio.to_thread(execute, call.client, args, call))


TOOL = ReminderTool()
