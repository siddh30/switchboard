"""Hermes plugin: the valve, inside an existing Hermes bot.

Hermes stays the default. While a thread is transferred, the message is answered
here and Hermes's model never sees it.
"""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.adapters import echo_adapters  # noqa: E402
from switchboard.store import Store  # noqa: E402
from switchboard.valve import BOT, DEFAULT, Valve  # noqa: E402

log = logging.getLogger(__name__)
KEPT_MESSAGES = 3


class HermesNative:
    """The real Hermes. It keeps its own session, so the ID is the thread's key."""

    label = "Hermes"

    def __init__(self, store):
        self.store = store

    async def start(self, brief):
        raise RuntimeError("Hermes sessions are created by Hermes")

    async def add_context(self, session_id, brief):
        self.store.db.execute("INSERT INTO notes VALUES (?, ?)", (session_id, brief))

    async def summarize(self, session_id):
        return "\n".join(f"- {m}" for m in self.store.echo_history(session_id))

    def remember(self, session_id, text):
        """Keep only the last few messages, to brief the next harness."""
        self.store.echo_append(session_id, text[:200])
        self.store.db.execute(
            "DELETE FROM echo_log WHERE session_id=? AND rowid NOT IN "
            "(SELECT rowid FROM echo_log WHERE session_id=? ORDER BY rowid DESC LIMIT ?)",
            (session_id, session_id, KEPT_MESSAGES))

    def take_notes(self, session_id):
        rows = self.store.db.execute(
            "SELECT text FROM notes WHERE session_id=? ORDER BY rowid", (session_id,)).fetchall()
        self.store.db.execute("DELETE FROM notes WHERE session_id=?", (session_id,))
        return "\n\n".join(r[0] for r in rows)


class Plugin:
    def __init__(self, path):
        self.store = Store(path)
        self.store.db.execute("CREATE TABLE IF NOT EXISTS notes (session_id TEXT, text TEXT)")
        self.hermes = HermesNative(self.store)
        adapters = echo_adapters(self.store)
        adapters[DEFAULT] = self.hermes
        self.valve = Valve(self.store, adapters)

    def render(self, replies):
        return "\n".join(
            r.text if r.speaker == BOT else f"**[{self.valve.label(r.speaker)}]** {r.text}"
            for r in replies)

    def command(self, action):
        async def handler(raw_args, session_key="", **_):
            if not session_key:
                return "Switchboard only works in a chat."
            self.store.set_session(session_key, DEFAULT, session_key)
            try:
                return await action(session_key, raw_args.strip().lower())
            except Exception:
                log.exception("switchboard command failed")
                return "⚠️ Switchboard failed. Check /harness to see who is open."

        return handler

    def transfer(self, target):
        async def action(key, args):
            if args not in ("", "fresh"):
                return f"Usage: /transfer-to-{target} [fresh]"
            return self.render(await self.valve.transfer(key, target, fresh=args == "fresh"))

        return self.command(action)

    def simple(self, method):
        async def action(key, _args):
            return self.render(await method(key))

        return self.command(action)

    async def status(self, key, _args):
        return self.valve.status(key)

    async def on_message(self, session_key="", text="", **_):
        try:
            name = self.valve.active(session_key)
        except Exception:
            log.exception("switchboard state unreadable; leaving the message to Hermes")
            return None
        try:
            if name == DEFAULT:
                self.hermes.remember(session_key, text)
                return None
            reply = self.render(await self.valve.message(session_key, text))
        except Exception:
            log.exception("switchboard failed")
            if name == DEFAULT:
                return None
            # Never let a failure hand a transferred message to Hermes.
            reply = "⚠️ Switchboard failed. Nothing was sent to Hermes. /reset-harness to return."
        return {"action": "handled", "reply": reply}

    def before_hermes_turn(self, **_):
        from gateway.session_context import get_session_env

        key = get_session_env("HERMES_SESSION_KEY", "")
        notes = self.hermes.take_notes(key) if key else ""
        return {"context": f"[Switchboard: report from another harness]\n{notes}"} if notes else None

    def register(self, ctx):
        for name, adapter in self.valve.adapters.items():
            if name != DEFAULT:
                ctx.register_command(f"transfer-to-{name}", self.transfer(name),
                                     description=f"Open {adapter.label}", args_hint="[fresh]")
        for command, method, help_text in (
            ("task-complete", self.valve.task_complete, "Save a summary and return to Hermes"),
            ("reset-harness", self.valve.reset_harness, "Return to Hermes without a summary"),
            ("new-task", self.valve.new_task, "New task in the same harness"),
        ):
            ctx.register_command(command, self.simple(method), description=help_text)
        ctx.register_command("harness", self.command(self.status),
                             description="Show which harness is open")
        ctx.register_hook("post_gateway_admission", self.on_message)
        ctx.register_hook("pre_llm_call", self.before_hermes_turn)


def register(ctx):
    from hermes_constants import get_hermes_home

    Plugin(str(get_hermes_home() / "switchboard.db")).register(ctx)
