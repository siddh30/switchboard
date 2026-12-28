"""The valve: exactly one harness is open per thread. Code decides, not a model."""

import asyncio
import json
import logging
import re
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from . import files as attachments
from .midturn import MidTurn
from .prompts import (CHECK_HERMES, CHECK_IN, DEFAULT, DO_IT, NO_PROJECT, SUGGESTION, SUMMARIZE,
                      WHAT_NEXT)
from .replies import BOT, Reply, silent
from .tasks import NeedProject, Tasks, named_project
from .turns import Turns

log = logging.getLogger(__name__)

YES = re.compile(r"\W*(yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|please do)"
                 r"( please| do it| go ahead| route( me)?( back)?| check( with hermes)?)?\W*",
                 re.IGNORECASE)
NO = re.compile(r"\W*(no|nope|nah|stay|not now)( thanks)?\W*", re.IGNORECASE)


async def chat(context, text):
    """Without a model to ask, every message simply goes through."""
    return "CHAT"


async def no_recall(records, text):
    """Without a model to ask, fall back to the most recent tasks."""
    return None


class Valve(MidTurn, Turns, Tasks):
    """Which harness is open, and every way of changing it."""

    def __init__(self, store, adapters, workspaces, tests=None, limit=2, environment=None, files_dir=None,
                 intent=chat, journal=None, routing=None,
                 recall=no_recall):
        self.store, self.adapters, self.workspaces = store, adapters, workspaces
        self.tests = tests or {}  # repo name -> test command
        self.environment = environment  # path to a note about your setup
        self.locks = defaultdict(asyncio.Lock)
        self.slots = asyncio.Semaphore(limit)
        self.running = {}  # thread_id -> asyncio task, for /stop
        self.intent, self.journal = intent, journal
        self.routing = routing  # notes from the weekly review that you approved
        self.recall = recall  # which earlier tasks a message is about
        self.reading = defaultdict(asyncio.Lock)  # keeps quick messages in order
        self.reported = {}  # task id -> the outside changes last mentioned
        self.doing = {}  # thread_id -> the latest step reported
        self.files_dir = Path(files_dir or tempfile.mkdtemp())
        self.settle = 2.0  # seconds to gather messages before restarting a harness
        self.live = {}  # thread_id -> (harness, Steering) for a turn that can be steered

    # --- small helpers ---
    def active(self, thread_id):
        return self.store.thread(thread_id)["active"]

    def label(self, name):
        return self.adapters[name].label if name in self.adapters else "Switchboard"

    def busy(self, thread_id):
        return self.locks[thread_id].locked()

    def _key(self, thread_id, name):
        """Where a session lives: Hermes keeps one per thread, the others one per task."""
        task = None if name == DEFAULT else self.store.open_task(thread_id)
        return f"{thread_id}#{task['id']}" if task else thread_id

    def _notice(self, text):
        return Reply(BOT, text)

    def log(self, **entry):
        """Every reading and what you then did: the examples to improve it with."""
        if self.journal:
            with open(self.journal, "a") as journal:
                journal.write(json.dumps({"at": int(time.time()), **entry}) + "\n")

    def _notes(self):
        if self.routing and self.routing.is_file():
            return "\nRouting notes the user approved:\n" + self.routing.read_text().strip()[:2000]
        return ""

    async def _read(self, thread_id, text, running):
        current = self.store.open_task(thread_id)
        if running:
            job = (current and current["title"]) or "the current request"
            state = f"Running now: {self.doing.get(thread_id, 'working')[:200]} (job: {job})."
        else:
            state = "Nothing is running."
        earlier = "; ".join(f"t-{t['id']:03d} {t['title'] or t['repo']}"
                            for t in self.store.tasks(thread_id, 8)
                            if not current or t["id"] != current["id"])
        context = f"{state}\nEarlier tasks: {earlier or 'none'}.{self._notes()}"
        async with self.reading[thread_id]:
            label = await self.intent(context, text)
        self.log(thread=thread_id, context=context, text=text, label=label)
        return label

    def forget_question(self, thread_id):
        self.store.take(thread_id, "asked")

    def _queued_files(self, thread_id):
        """Files that arrived while something was running."""
        return attachments.kept(self.files_dir / f"queued-{thread_id}")

    def recover(self):
        """After a restart: what was cut off. Nothing is run again on its own."""
        notices = []
        for thread_id in self.store.threads_with("running", "queued", "added"):
            if not thread_id.isdigit():
                continue  # the terminal shares this database
            running = self.store.take(thread_id, "running")
            unsent = self.store.take(thread_id, "queued", []) + self.store.take(thread_id, "added", [])
            text = "⚠️ I restarted."
            if running:
                text = (f"⚠️ I restarted while {self.label(running['harness'])} was working on: "
                        f"{running['what'][:300]}\nIt did not finish. Files already written are "
                        "kept; send the request again to carry on.")
            if unsent:
                text += "\nNot passed on, send again if still wanted: " + " / ".join(unsent)[:700]
            notices.append((thread_id, text))
        return notices

    async def _guard(self, thread_id, work, retry=None, what=""):
        """One action per thread at a time, cancellable with stop()."""
        if self.busy(thread_id):
            return [self._notice("⏳ Still working on your last request. /stop to cancel it.")]
        async with self.locks[thread_id]:
            if what:
                self.store.put(thread_id, "running",
                               {"what": what, "harness": self.active(thread_id)})
            task = self.running[thread_id] = asyncio.ensure_future(work())
            try:
                replies = await task
                # A hand-off already in flight goes first; the queue follows it.
                if not any(r.then for r in replies):
                    replies[-1].then = "\n".join(self.store.take(thread_id, "queued", [])) or None
                return replies
            except NeedProject:
                self.store.put(thread_id, "retry", retry)
                names = self.workspaces.names()
                if not names:
                    text = "You have no projects yet. /repo new:True creates one."
                else:
                    text = f"Sure. Which project do you mean: {', '.join(names)}?"
            except asyncio.CancelledError:
                text = "⏹️ Stopped. Nothing was switched or deleted."
            except Exception as error:
                log.exception("action failed")
                text = (f"⚠️ Failed: {str(error)[-700:]}\n"
                        f"Open: {self.label(self.active(thread_id))}")
            finally:
                self.running.pop(thread_id, None)
                self.store.take(thread_id, "running")
            dropped = self.store.take(thread_id, "queued")
            attachments.discard(self.files_dir / f"queued-{thread_id}")
            if dropped:
                text += "\nNot passed on, send again if still wanted: " + " / ".join(dropped)[:500]
            return [self._notice(text)]

    def stop(self, thread_id):
        task = self.running.get(thread_id)
        if task:
            task.cancel()
        return [self._notice("Stopping..." if task else "Nothing is running here.")]

    async def message(self, thread_id, text, progress=silent, files=(), read=True):
        """read=False for hand-offs and buttons: send as it is, without judging it."""
        replies = await self.interject(thread_id, text, files)
        if replies is not None:
            return replies
        files = list(files) + self._queued_files(thread_id)
        retry = self.store.take(thread_id, "retry")
        if retry and self.active(thread_id) == DEFAULT:
            project = named_project(text, self.workspaces.names())
            if project:
                self._use(thread_id, project)
                action, target, *rest = retry
                return await getattr(self, action)(thread_id, target, *rest, progress)

        asked = self.store.take(thread_id, "asked")
        if asked and self.active(thread_id) != DEFAULT:
            if YES.fullmatch(text):
                return await self.route_back(thread_id, asked, progress)
            if NO.fullmatch(text):
                return [self._notice(f"Staying with {self.label(self.active(thread_id))}.")]

        label = await self._read(thread_id, text, running=False) if read else "CHAT"
        if self.busy(thread_id):  # something started while we were reading
            return self.queue(thread_id, text, files)
        # Past work is looked up only when asked for. A harness checks its own items itself.
        if label in ("RESUME", "PAST") and self.active(thread_id) == DEFAULT and not files:
            records = self._task_records(thread_id)
            found = await self.recall(records, text) if records else []
            if label == "RESUME":
                choices = self._choices(thread_id, text, found)
                if choices:
                    return [Reply(BOT, "Pick an earlier task back up?", tasks=choices,
                                  original=text)]
            matched = self._task_records(thread_id, found) if found else records
            self.store.add_note(thread_id, DEFAULT, (
                "The task records that match the question:\n" if found else
                "No record clearly matches. All task records:\n") + (matched or "none yet")
                + "\nThe user picks one up by saying 'pick up t-<number>'.")

        async def work():
            name, request = self.active(thread_id), text
            if name != DEFAULT and not text.startswith("You have just been"):
                request = await self._settle_project(thread_id, text)
            reply = await self._turn(thread_id, name, request, progress, files)
            suggestion = None
            if name == DEFAULT:
                match = SUGGESTION.search(reply)
                if match:
                    suggestion = (match.group(1).lower(), match.group(2))
                    reply = SUGGESTION.sub("", reply).strip() or "This is work for another harness."
            if name == DEFAULT and not suggestion and label in ("CODE", "REVIEW"):
                suggestion = ("codex" if label == "REVIEW" else "opencode", text)
            if suggestion and reply == "This is work for another harness.":
                reply = f"That's a job for {self.label(suggestion[0])}."
            route_back = None
            match = name != DEFAULT and CHECK_HERMES.search(reply)
            if match:
                route_back = match.group(1)
                self.store.put(thread_id, "asked", route_back)
                reply = CHECK_HERMES.sub("", reply).strip() or (
                    "I don't see that in this task. Do you want me to route back to Hermes to "
                    "check for it?")
            if suggestion:
                self.log(thread=thread_id, event="offered", to=suggestion[0], text=suggestion[1])
            replies = [Reply(name, reply, suggestion, route_back=route_back)]
            return replies + await self._after_work(thread_id, name, progress)

        return await self._guard(thread_id, work, what=text)

    async def _brief(self, thread_id, source, progress, request=None):
        if not self.store.session(self._key(thread_id, source), source):
            return ""
        await progress(f"asking {self.label(source)} for a summary")
        try:
            ask = SUMMARIZE + (f" The request being handed over is: {request}. Include only "
                               "what matters for it, not finished tasks." if request else "")
            summary = await self._turn(thread_id, source, ask, progress)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            raise RuntimeError(f"Couldn't summarize ({error}). Transfer with fresh to go "
                               "without context.") from error
        summary = SUGGESTION.sub("", summary).strip()
        if not summary:
            raise RuntimeError(f"{self.label(source)} returned an empty summary. Try again, or "
                               "transfer with fresh.")
        return f"Summary from {self.label(source)}:\n{summary}"

    async def _open(self, thread_id, target, fresh, progress, task_text=None):
        """Switch the pipe. Everything that can fail happens before the switch."""
        source = self.active(thread_id)
        if target != DEFAULT:
            if not await self.adapters[target].ready():
                raise RuntimeError(f"Couldn't reach {self.label(target)}. You're still with "
                                   f"{self.label(source)}.")
            task = await self._ensure_task(thread_id, task_text, ask_later=True)
        brief = "" if fresh else await self._brief(thread_id, source, progress, task_text)
        if fresh:
            self.store.drop_session(self._key(thread_id, target), target)
        if brief:
            stat = ""
            if target != DEFAULT:
                stat = await self.workspaces.commit(task["id"], task["base"])
            self.store.add_note(self._key(thread_id, target), target,
                                brief + (f"\n\nChanged files:\n{stat}" if stat else ""))
        self.store.set_thread(thread_id, "active", target)
        return brief

    async def transfer(self, thread_id, target, fresh=False, task_text=None, progress=silent):
        async def work():
            if target not in self.adapters or target == DEFAULT:
                return [self._notice(f"Unknown harness: {target}")]
            if self.active(thread_id) == target and not fresh:
                return [self._notice(f"You're already with {self.label(target)}.")]
            brief = await self._open(thread_id, target, fresh, progress, task_text)
            self.log(thread=thread_id, event="transfer", to=target, fresh=fresh,
                     suggested=bool(task_text))
            task = self.store.open_task(thread_id)
            mode = "fresh session" if fresh else "with context" if brief else "no context yet"
            text = (f"🔀 Transferred to {self.label(target)} ({mode}) · {task['repo']} · "
                    f"t-{task['id']:03d}\nHermes is out until /task-complete.")
            notice = self._notice(f"{text}\n{brief}" if brief else text)
            # The new harness always speaks next: on your request, or to ask what to do.
            if self.store.get(thread_id, "unchosen"):
                projects = ", ".join(n for n in self.workspaces.names() if n != "scratch")
                notice.text = (f"🔀 Transferred to {self.label(target)} ({mode}).\n"
                               "Hermes is out until /task-complete.")
                notice.then = NO_PROJECT.format(projects=projects or "none") + (
                    DO_IT.format(request=task_text) if task_text else WHAT_NEXT)
            else:
                notice.then = task_text or CHECK_IN.format(repo=task["repo"])
            return [notice]

        return await self._guard(thread_id, work, ["transfer", target, fresh, task_text],
                                 task_text or f"moving to {self.label(target)}")

    async def delegate(self, thread_id, target, task_text, progress=silent):
        """Hand one approved task to a harness; you stay with Hermes."""
        async def work():
            if self.active(thread_id) != DEFAULT:
                return [self._notice("Delegation starts from Hermes.")]
            if not await self.adapters[target].ready():
                raise RuntimeError(f"Couldn't reach {self.label(target)}.")
            await self._ensure_task(thread_id, task_text)
            self.log(thread=thread_id, event="delegate", to=target, text=task_text)
            text = await self._turn(thread_id, target, task_text, progress)
            after = await self._after_work(thread_id, target, progress)
            report = f"{self.label(target)} was asked: {task_text}\nIt reported:\n{text}"
            report += "".join(f"\n{r.text}" for r in after)
            self.store.add_note(thread_id, DEFAULT, report)
            return [Reply(target, text)] + after

        return await self._guard(thread_id, work, ["delegate", target, task_text], task_text)

    async def reset_harness(self, thread_id):
        async def work():
            self.log(thread=thread_id, event="reset", left=self.active(thread_id))
            self.store.set_thread(thread_id, "active", DEFAULT)
            return [self._notice("↩️ Back with Hermes. No summary sent; your work is kept.")]

        return await self._guard(thread_id, work)

    async def reset_session(self, thread_id):
        """Forget the open harness's conversation. Task files and branches stay."""
        async def work():
            name = self.active(thread_id)
            self.store.drop_session(self._key(thread_id, name), name)
            if name == DEFAULT:
                attachments.discard(self.shelf(thread_id, DEFAULT))
            return [self._notice(f"🧹 {self.label(name)} starts a new session with your next "
                                 "message. Files and branches are unchanged.")]

        return await self._guard(thread_id, work)

    async def reset_thread(self, thread_id):
        """Every harness starts over in this thread. Project, tasks and files stay."""
        async def work():
            self.store.forget_chat(thread_id)
            attachments.discard(self.shelf(thread_id, DEFAULT))
            self.store.set_thread(thread_id, "active", DEFAULT)
            return [self._notice("🧹 Fresh start: every harness begins a new conversation. "
                                 "Project, tasks, files and branches are unchanged.")]

        return await self._guard(thread_id, work)

    def status(self, thread_id):
        row, task = self.store.thread(thread_id), self.store.open_task(thread_id)
        parts = [f"Active: {self.label(row['active'])}"]
        if row["repo"]:
            parts.append(row["repo"])
        if task:
            parts.append(f"t-{task['id']:03d}")
        if self.busy(thread_id):
            parts.append("working")
        return " · ".join(parts)
