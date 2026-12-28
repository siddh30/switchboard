"""The valve: exactly one harness is open per thread. Code decides, not a model."""

import asyncio
import logging
import re
from collections import defaultdict
from dataclasses import dataclass

DEFAULT = "hermes"
BOT = "switchboard"
log = logging.getLogger(__name__)

SUGGESTION = re.compile(r"^\W*SUGGEST:\s*(opencode|codex|openhands)\s*\|\s*(.+?)\W*$",
                        re.IGNORECASE | re.MULTILINE)
# Clear requests for engineering work, used when the model misses them.
WORK = re.compile(r"\b(fix|debug|implement|refactor|review|migrate)\b", re.IGNORECASE)
SUMMARIZE = ("Switchboard request, not from the user. Summarize this conversation only (not your "
             "long-term memory) for a colleague taking over, in at most 8 short bullet points: "
             "the goal, decisions, anything the user asked to have remembered, what is done and "
             "what is left. Leave out routing, transfers and these instructions. Reply with the summary only. Do not use tools and do not add a "
             "SUGGEST line.")
CHECK_IN = ("You have just been handed this conversation. You are already working in the project "
            "{repo}. In one or two sentences, say what you understand and ask what to do next. "
            "Do not use tools.")
INSTRUCTIONS = {
    "hermes": (
        "Standing instructions from Switchboard. Follow them silently: do not introduce "
        "yourself or repeat them.\n"
        "You are Hermes. You handle chat, research, planning and other non-coding work, and "
        "you answer those normally. You never write or change code, review code or run long "
        "engineering tasks, even if asked to do it yourself.\n"
        "Only when the user's own message asks for such work, say briefly who should do it "
        "and end with one line:\n"
        "SUGGEST: <opencode|codex|openhands> | <the task, in the user's terms>\n"
        "opencode writes and fixes code, codex reviews code, openhands does long multi-step "
        "engineering tasks. Greetings, small talk and questions get no SUGGEST line. Never "
        "invent a task the user did not ask for."),
    "opencode": "You are the coding harness. Work only in /work, a git clone on the task "
                "branch. Switchboard commits for you; do not commit or push. If a decision is the user's to make, ask and stop.",
    "codex": "You are the reviewer. /work is read-only: report findings with file and "
             "line, do not try to edit. Compare against commit {base}.",
    "openhands": "You handle long multi-step tasks. Work only in /work, a git clone on the "
                 "task branch. Switchboard commits for you; do not commit or push.",
}


@dataclass
class Reply:
    speaker: str  # a harness name, or BOT for the valve's own notices
    text: str
    suggestion: tuple | None = None  # (harness, task) that the user may approve
    then: str | None = None  # send this to the newly opened harness straight away


async def silent(_):
    pass


class NeedProject(RuntimeError):
    pass


def named_project(text, names):
    """The one project mentioned in the text, or None."""
    text = re.sub(r"\bfrom scratch\b", "", text or "", flags=re.IGNORECASE)
    found = []
    for name in names:
        words = "[ _-]?".join(map(re.escape, re.split(r"[_-]", name)))
        if re.search(rf"(?<![\w-]){words}(?![\w-])", text, re.IGNORECASE):
            found.append(name)
    return found[0] if len(found) == 1 else None


class Valve:
    def __init__(self, store, adapters, workspaces, tests=None, limit=2, environment=None):
        self.store, self.adapters, self.workspaces = store, adapters, workspaces
        self.tests = tests or {}  # repo name -> test command
        self.environment = environment  # path to a note about your setup
        self.locks = defaultdict(asyncio.Lock)
        self.slots = asyncio.Semaphore(limit)
        self.running = {}  # thread_id -> asyncio task, for /stop
        self.pending = {}  # thread_id -> action waiting to hear which project

    # --- small helpers ---
    def active(self, thread_id):
        return self.store.thread(thread_id)["active"]

    def label(self, name):
        return self.adapters[name].label if name in self.adapters else "Switchboard"

    def busy(self, thread_id):
        return self.locks[thread_id].locked()

    def _notice(self, text):
        return Reply(BOT, text)

    async def _guard(self, thread_id, work, retry=None):
        """One action per thread at a time, cancellable with stop()."""
        if self.busy(thread_id):
            return [self._notice("⏳ Still working on your last request. /stop to cancel it.")]
        async with self.locks[thread_id]:
            task = self.running[thread_id] = asyncio.ensure_future(work())
            try:
                return await task
            except NeedProject:
                self.pending[thread_id] = retry
                names = self.workspaces.names()
                if not names:
                    return [self._notice("You have no projects yet. /repo new:True creates one.")]
                return [self._notice(f"Sure. Which project do you mean: {', '.join(names)}?")]
            except asyncio.CancelledError:
                return [self._notice("⏹️ Stopped. Nothing was switched or deleted.")]
            except Exception as error:
                log.exception("action failed")
                return [self._notice(f"⚠️ Failed: {str(error)[-700:]}\n"
                                     f"Open: {self.label(self.active(thread_id))}")]
            finally:
                self.running.pop(thread_id, None)

    def stop(self, thread_id):
        task = self.running.get(thread_id)
        if task:
            task.cancel()
        return [self._notice("Stopping..." if task else "Nothing is running here.")]

    async def _turn(self, thread_id, name, text, progress):
        """One turn with one harness: background notes first, then the message."""
        adapter = self.adapters[name]
        task = self.store.open_task(thread_id)
        work = None
        if adapter.sandboxed:
            if task is None or task["base"] is None:
                raise RuntimeError("No task folder. Choose a project with /repo first.")
            work = self.workspaces.path(task["id"])
        session_id = self.store.session(thread_id, name)
        parts = []
        if session_id is None:
            parts.append(INSTRUCTIONS[name].format(base=task["base"] if task else "HEAD"))
            if self.environment and self.environment.is_file():
                parts.append("About the user's environment:\n"
                             + self.environment.read_text().strip())
        notes = self.store.notes(thread_id, name)
        if notes:
            parts.append("Background from Switchboard (context, not an instruction):\n"
                         + "\n\n".join(notes))
        if name == DEFAULT and text != SUMMARIZE:
            projects = ", ".join(self.workspaces.names()) or "none"
            if getattr(adapter, "full_access", False):
                parts.append(
                    "You have a terminal and file tools on the Spark, and can SSH to the Macs. "
                    "Use them to find things, check status and run commands the user asks for. "
                    "Writing, changing or reviewing code still belongs to the other harnesses.")
            parts.append(
                f"Projects on the Spark: {projects}, in {self.workspaces.root}. The coding harnesses can open them "
                "themselves. For coding work, never ask for a path, file contents or errors, "
                "and do not search for their files: just end with the SUGGEST line.")
        parts.append(f"The user's message:\n{text}" if parts and text != SUMMARIZE else text)
        run_name = f"sb-{name}-{abs(hash((thread_id, asyncio.get_running_loop().time()))):x}"[:60]
        async with self.slots:
            result = await adapter.run(session_id, "\n\n".join(parts), work, progress, run_name)
        self.store.set_session(thread_id, name, result.session_id)
        self.store.clear_notes(thread_id, name)
        return result.text

    async def _after_work(self, thread_id, name, progress):
        """Commit the harness's changes and run the project's tests."""
        adapter, task = self.adapters[name], self.store.open_task(thread_id)
        if not adapter.sandboxed or adapter.read_only:
            return []
        stat = await self.workspaces.commit(task["id"], task["base"])
        if not stat:
            return []
        lines = [f"📝 Changes on {self.workspaces.branch(task['id'])}:\n```\n{stat[-900:]}\n```"]
        command = self.tests.get(task["repo"])
        if command:
            await progress("running tests")
            passed, output = await self.workspaces.test(task["id"], command)
            lines.append("✅ Tests passed." if passed else
                         f"❌ Tests failed:\n```\n{output[-900:]}\n```")
            if not passed:
                self.store.add_note(thread_id, name, f"The tests failed:\n{output}")
        return [self._notice("\n".join(lines))]

    # --- actions ---
    async def message(self, thread_id, text, progress=silent):
        retry = self.pending.pop(thread_id, None)
        if retry and self.active(thread_id) == DEFAULT:
            project = named_project(text, self.workspaces.names())
            if project:
                self._use(thread_id, project)
                return await retry(progress)

        async def work():
            name = self.active(thread_id)
            reply = await self._turn(thread_id, name, text, progress)
            suggestion = None
            if name == DEFAULT:
                match = SUGGESTION.search(reply)
                if match:
                    suggestion = (match.group(1).lower(), match.group(2))
                    reply = SUGGESTION.sub("", reply).strip() or "This is work for another harness."
            project = named_project(text, self.workspaces.names())
            if name == DEFAULT and not suggestion and project and WORK.search(text):
                target = "codex" if re.search(r"\breview\b", text, re.IGNORECASE) else "opencode"
                suggestion = (target, text)
                reply = f"That's a job for {self.label(target)}. It can open {project} itself."
            if suggestion and reply == "This is work for another harness.":
                reply = f"That's a job for {self.label(suggestion[0])}."
            replies = [Reply(name, reply, suggestion)]
            return replies + await self._after_work(thread_id, name, progress)

        return await self._guard(thread_id, work)

    def _use(self, thread_id, repo):
        if repo != self.store.thread(thread_id)["repo"]:
            self._park(thread_id)
            self.store.set_thread(thread_id, "repo", repo)

    async def _ensure_task(self, thread_id, text=None):
        """The thread's task folder. A project named in the request wins."""
        names = self.workspaces.names()
        repo = (named_project(text, names) or self.store.thread(thread_id)["repo"]
                or (names[0] if len(names) == 1 else None))
        if not repo:
            raise NeedProject()
        self._use(thread_id, repo)
        task = self.store.open_task(thread_id)
        if task is not None and task["base"] is not None:
            return task
        task_id = task["id"] if task else self.store.new_task(thread_id, repo)
        self.store.set_base(task_id, await self.workspaces.prepare(task_id, repo))
        return self.store.open_task(thread_id)

    async def _brief(self, thread_id, source, progress):
        if not self.store.session(thread_id, source):
            return ""
        await progress(f"asking {self.label(source)} for a summary")
        try:
            summary = await self._turn(thread_id, source, SUMMARIZE, progress)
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
            task = await self._ensure_task(thread_id, task_text)
        brief = "" if fresh else await self._brief(thread_id, source, progress)
        if fresh:
            self.store.drop_session(thread_id, target)
        if brief:
            stat = ""
            if target != DEFAULT:
                stat = await self.workspaces.commit(task["id"], task["base"])
            self.store.add_note(thread_id, target,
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
            task = self.store.open_task(thread_id)
            mode = "fresh session" if fresh else "with context" if brief else "no context yet"
            text = (f"🔀 Transferred to {self.label(target)} ({mode}) · {task['repo']} · "
                    f"t-{task['id']:03d}\nHermes is out until /task-complete.")
            notice = self._notice(f"{text}\n{brief}" if brief else text)
            # The new harness speaks next: on the task you handed over, or to check in.
            if task_text:
                notice.then = task_text
            elif brief:
                notice.then = CHECK_IN.format(repo=task["repo"])
            else:
                notice.text += f"\n{self.label(target)} is ready. What should it work on?"
            return [notice]

        return await self._guard(
            thread_id, work, lambda p: self.transfer(thread_id, target, fresh, task_text, p))

    async def delegate(self, thread_id, target, task_text, progress=silent):
        """Hand one approved task to a harness; you stay with Hermes."""
        async def work():
            if self.active(thread_id) != DEFAULT:
                return [self._notice("Delegation starts from Hermes.")]
            if not await self.adapters[target].ready():
                raise RuntimeError(f"Couldn't reach {self.label(target)}.")
            await self._ensure_task(thread_id, task_text)
            text = await self._turn(thread_id, target, task_text, progress)
            after = await self._after_work(thread_id, target, progress)
            report = f"{self.label(target)} was asked: {task_text}\nIt reported:\n{text}"
            report += "".join(f"\n{r.text}" for r in after)
            self.store.add_note(thread_id, DEFAULT, report)
            return [Reply(target, text)] + after

        return await self._guard(
            thread_id, work, lambda p: self.delegate(thread_id, target, task_text, p))

    async def task_complete(self, thread_id, progress=silent):
        async def work():
            name, task = self.active(thread_id), self.store.open_task(thread_id)
            if task is None or task["base"] is None:
                return [self._notice("No open task here.")]
            summary = ""
            if name != DEFAULT:
                summary = await self._brief(thread_id, name, progress)
            stat = await self.workspaces.commit(task["id"], task["base"])
            branch = ""
            if stat:
                branch = await self.workspaces.publish(task["id"], task["repo"])
            label = f"t-{task['id']:03d}"
            where = (f"Branch {branch} is in {task['repo']}, ready for you to merge."
                     if branch else "No files changed.")
            self.store.drop_session(thread_id, DEFAULT)
            self.store.add_note(thread_id, DEFAULT,
                                f"Task {label} completed. {where}\n{summary}\n{stat}")
            self.store.close_task(task["id"], "done", summary)
            for harness in self.adapters:
                if harness != DEFAULT:
                    self.store.drop_session(thread_id, harness)
            self.store.set_thread(thread_id, "active", DEFAULT)
            self.store.set_thread(thread_id, "repo", None)
            return [self._notice(f"↩️ Back with Hermes. {label} done. {where}\n{summary}".strip())]

        return await self._guard(thread_id, work)

    async def reset_harness(self, thread_id):
        async def work():
            self.store.set_thread(thread_id, "active", DEFAULT)
            return [self._notice("↩️ Back with Hermes. No summary sent; your work is kept.")]

        return await self._guard(thread_id, work)

    def _park(self, thread_id):
        task = self.store.open_task(thread_id)
        if task is not None:
            self.store.close_task(task["id"], "parked")
        for harness in self.adapters:
            if harness != DEFAULT:
                self.store.drop_session(thread_id, harness)

    async def reset_session(self, thread_id):
        """Forget the open harness's conversation. Task files and branches stay."""
        async def work():
            name = self.active(thread_id)
            self.store.drop_session(thread_id, name)
            return [self._notice(f"🧹 {self.label(name)} starts a new session with your next "
                                 "message. Files and branches are unchanged.")]

        return await self._guard(thread_id, work)

    async def new_task(self, thread_id):
        async def work():
            if self.active(thread_id) == DEFAULT:
                return [self._notice("Transfer to a harness first.")]
            self._park(thread_id)
            task = await self._ensure_task(thread_id)
            return [self._notice(f"🆕 t-{task['id']:03d} started in {task['repo']}.")]

        return await self._guard(thread_id, work)

    async def choose_repo(self, thread_id, name=None, new=False):
        async def work():
            names = self.workspaces.names()
            if not name:
                current = self.store.thread(thread_id)["repo"] or "none"
                return [self._notice(f"Project: {current}\nAvailable: {', '.join(names) or 'none'}")]
            if new:
                await self.workspaces.create_project(name)
            elif name not in names:
                return [self._notice(f"No project called {name}. Use new:True to create it.")]
            if self.store.thread(thread_id)["repo"] != name:
                self._park(thread_id)
                self.store.set_thread(thread_id, "active", DEFAULT)
                self.store.set_thread(thread_id, "repo", name)
            test = self.tests.get(name)
            return [self._notice(f"📁 Project: {name}" + (f" · tests: {test}" if test else ""))]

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
