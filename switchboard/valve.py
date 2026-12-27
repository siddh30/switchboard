"""The valve: exactly one harness is open per thread. Code decides, not a model."""

import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass

DEFAULT = "hermes"
BOT = "switchboard"
log = logging.getLogger(__name__)


@dataclass
class Reply:
    speaker: str  # a harness name, or BOT for the valve's own notices
    text: str


class Valve:
    def __init__(self, store, adapters):
        self.store = store
        self.adapters = adapters
        self.locks = defaultdict(asyncio.Lock)

    def active(self, thread_id):
        return self.store.active(thread_id) or DEFAULT

    def label(self, name):
        return self.adapters[name].label if name in self.adapters else "Switchboard"

    def busy(self, thread_id):
        return self.locks[thread_id].locked()

    async def _session(self, thread_id, name, brief=None):
        session_id = self.store.session(thread_id, name)
        if session_id is None:
            session_id = await self.adapters[name].start(brief)
            self.store.set_session(thread_id, name, session_id)
        elif brief:
            await self.adapters[name].add_context(session_id, brief)
        return session_id

    async def message(self, thread_id, text):
        async with self.locks[thread_id]:
            name = self.active(thread_id)
            try:
                session_id = await self._session(thread_id, name)
                return [Reply(name, await self.adapters[name].send(session_id, text))]
            except Exception:
                log.exception("send to %s failed", name)
                return [self._notice(f"⚠️ {self.label(name)} failed. You're still with it; "
                                     "try again or /reset-harness.")]

    async def transfer(self, thread_id, target, fresh=False):
        if target not in self.adapters:
            return [self._notice(f"Unknown harness: {target}")]
        if self.busy(thread_id):
            return [self._busy()]
        async with self.locks[thread_id]:
            source = self.active(thread_id)
            if source == target and not fresh:
                return [self._notice(f"You're already with {self.label(target)}.")]

            brief = ""
            source_session = self.store.session(thread_id, source)
            if not fresh and source_session:
                try:
                    brief = await self.adapters[source].summarize(source_session)
                except Exception:
                    log.exception("summary from %s failed", source)
                    return [self._notice(
                        f"⚠️ Couldn't summarize. You're still with {self.label(source)}. "
                        "Transfer with fresh to go without context.")]

            try:
                adapter = self.adapters[target]
                session_id = None if fresh else self.store.session(thread_id, target)
                if session_id is None:
                    session_id = await adapter.start(brief or None)
                elif brief:
                    await adapter.add_context(session_id, brief)
            except Exception:
                log.exception("transfer to %s failed", target)
                return [self._notice(f"⚠️ Couldn't reach {self.label(target)}. "
                                     f"You're still with {self.label(source)}.")]

            # Only now, with a working session, is the pipe switched.
            self.store.set_session(thread_id, target, session_id)
            self.store.set_active(thread_id, target)
            if target != DEFAULT and self.store.open_task(thread_id) is None:
                self.store.new_task(thread_id)

            mode = "fresh session" if fresh else "with context" if brief else "no context yet"
            text = f"🔀 Transferred to {self.label(target)} ({mode})"
            if brief:
                text += f"\n{brief}"
            return [self._notice(text)]

    async def task_complete(self, thread_id):
        if self.busy(thread_id):
            return [self._busy()]
        async with self.locks[thread_id]:
            name = self.active(thread_id)
            task_id = self.store.open_task(thread_id)
            if name == DEFAULT or task_id is None:
                return [self._notice("No task to complete here. Transfer to a harness first.")]
            try:
                session_id = self.store.session(thread_id, name)
                summary = await self.adapters[name].summarize(session_id)
                sessions = self.store.sessions(thread_id)
                report = (f"Task t-{task_id:03d} completed in {self.label(name)}.\n{summary}\n"
                          f"Sessions: {json.dumps(sessions)}")
                await self._session(thread_id, DEFAULT, report)
            except Exception:
                log.exception("completing task failed")
                return [self._notice(f"⚠️ Couldn't save the summary. You're still with "
                                     f"{self.label(name)}, and the task is still open.")]
            self.store.close_task(task_id, "done", summary, json.dumps(sessions))
            self.store.clear_sessions(thread_id, keep=DEFAULT)
            self.store.set_active(thread_id, DEFAULT)
            return [self._notice(f"↩️ Back with Hermes. t-{task_id:03d} saved.\n{summary}".strip())]

    async def reset_harness(self, thread_id):
        if self.busy(thread_id):
            return [self._busy()]
        async with self.locks[thread_id]:
            self.store.set_active(thread_id, DEFAULT)
            return [self._notice("↩️ Back with Hermes. No summary sent; your work is kept.")]

    async def new_task(self, thread_id):
        if self.busy(thread_id):
            return [self._busy()]
        async with self.locks[thread_id]:
            name = self.active(thread_id)
            if name == DEFAULT:
                return [self._notice("Transfer to a harness first.")]
            try:
                session_id = await self.adapters[name].start(None)
            except Exception:
                log.exception("new task failed")
                return [self._notice("⚠️ Couldn't start a new session. Nothing changed.")]
            old = self.store.open_task(thread_id)
            if old is not None:
                self.store.close_task(old, "parked", None, json.dumps(self.store.sessions(thread_id)))
            self.store.clear_sessions(thread_id, keep=DEFAULT)
            self.store.set_session(thread_id, name, session_id)
            task_id = self.store.new_task(thread_id)
            return [self._notice(f"🆕 t-{task_id:03d} started in {self.label(name)}.")]

    def status(self, thread_id):
        name = self.active(thread_id)
        task_id = self.store.open_task(thread_id)
        task = f" · t-{task_id:03d}" if task_id else ""
        busy = " · working" if self.busy(thread_id) else ""
        return f"Active: {self.label(name)}{task}{busy}"

    def _notice(self, text):
        return Reply(BOT, text)

    def _busy(self):
        return self._notice("⏳ Still working on your last message. Try again when it's done.")
