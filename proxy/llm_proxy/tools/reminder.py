"""
`reminder` : le modèle programme une TÂCHE que le proxy mènera plus tard,
sans navigateur — une fois (dans N minutes, à une date) ou selon un cron
(storage/reminders.py ; le déclenchement : ui/reminder_turn.py). Comme les
tâches planifiées de Claude : chaque déclenchement est un tour à part, dans
la conversation dédiée du rappel (l'historique du compte), SANS
l'historique de la conversation qui l'a créé ; la consigne doit donc se
suffire. Sa réponse part aussi au webhook sortant nommé, s'il y en a un.

  create  {name, prompt, delay_minutes | at | cron, timezone?, tools?, webhook?}
  list    {}
  delete  {name}

Ce qu'un rappel pourra faire est FIGÉ à sa création : le modèle de la
conversation, les types d'outils hébergés de `tools` (parmi ceux que la
clé a le droit d'utiliser) et les droits d'outils de la clé ; ils sont
revérifiés à chaque déclenchement. Refusé : sur un proxy ouvert (sans
compte, tous les clients partageraient leurs rappels), en incognito, et
dans un tour mené par le proxy sans navigateur (HEADLESS : un webhook
entrant, un rappel) — un tiers qui écrit à un entrant, ou une page lue
pendant un rappel, ne programme pas de tâches.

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
from ..core.settings import INCOGNITO
from ..storage import reminders, stats
from . import webhook
from .contract import Call, Result, Tool, ToolError, ToolName

ENABLED = config.flag("tools.reminder.enabled", False)
UI_CHAT = config.flag("ui.chat", False)
NAME = ToolName.REMINDER
COMMANDS = ("create", "list", "delete")
# Vrai pendant un tour mené par le proxy sans navigateur (webhook_turn.complete :
# un webhook entrant, un rappel) : l'outil y refuse de programmer.
HEADLESS: contextvars.ContextVar[bool] = contextvars.ContextVar("headless_turn", default=False)


def _when(ts: float | None, tz: str) -> str:
    if not ts:
        return "never"
    return dt.datetime.fromtimestamp(ts, cron.zone(tz)).strftime("%Y-%m-%d %H:%M")


def describe(r: dict) -> str:
    """Une ligne pour le modèle."""
    rule = f"cron {r['cron']!r}" if r["cron"] else "once"
    state = f"next {_when(r['next'], r['tz'])} ({r['tz']})" if r["next"] else "paused"
    if not r["next"] and not r["cron"]:
        state = "done"
    out = f"{json.dumps(r['name'], ensure_ascii=False)}: {rule}, {state}"
    if r["last_error"]:
        out += f", last error: {r['last_error']}"
    return out


def _types() -> set[str]:
    """Les types d'outils hébergés qu'un rappel peut recevoir : ceux du chat
    de la page permis à la clé de la requête (GRANTED), sauf lui-même."""
    from . import Hosted, Offer
    return {k for t in Hosted(offer=Offer.WEB).tools for k in t.kinds} - {NAME}


def _create(owner: str, args: dict, call: Call) -> str:
    tz = str(args.get("timezone") or reminders.TIMEZONE)
    fields = {"name": args.get("name"), "prompt": args.get("prompt"), "model": call.model,
              "tz": tz, "account": fairshare.ACCOUNT.get(),
              "api_key_id": stats.CLIENT.get() or owner}
    rights = accounts.GRANTED.get()
    fields["rights"] = None if rights is None else sorted(rights)
    tools = args.get("tools") or []
    if not isinstance(tools, list):
        raise ToolError("invalid_input", "`tools` must be a list of tool types.")
    allowed = _types()
    if refused := [t for t in tools if t not in allowed]:
        raise ToolError("invalid_input", (
            f"tools not available to a reminder: {', '.join(map(str, refused))}; "
            f"available: {', '.join(sorted(allowed)) or 'none'}."))
    fields["tools"] = tools
    wanted = str(args.get("webhook") or "").strip()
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
    then = f" then {r['cron']!r} until {_when(r['expires'], r['tz'])}" if r["cron"] else ""
    return (f"Reminder {json.dumps(r['name'], ensure_ascii=False)} scheduled: first run "
            f"{_when(r['next'], r['tz'])} ({r['tz']}){then}. It runs without this "
            "conversation: its answer goes to its own conversation in the user's chat history"
            + (f" and to the webhook {args['webhook']!r}" if fields["reply"] else "") + ".")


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
    if command is _create:
        if not auth_required():
            raise ToolError("unavailable", "reminders need accounts or API keys on this proxy.")
        if INCOGNITO.get():
            raise ToolError("unavailable", "no reminder in an incognito conversation.")
        if HEADLESS.get():
            raise ToolError("unavailable", (
                "reminders can only be scheduled from the user's own conversation, "
                "not from a webhook or a reminder run."))
        if not call.model:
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
