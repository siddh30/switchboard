"""Tasks and projects: start, park, pick back up, complete."""

import re

from . import files as attachments
from .prompts import CHECK_IN, DEFAULT, SUGGESTION
from .replies import Reply, silent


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


class Tasks:
    """Everything that changes which task or project a thread is on."""

    # --- actions ---
    def _choices(self, thread_id, text, found=None):
        """Up to three tasks to offer: those that matched, or else the latest."""
        current = self.store.open_task(thread_id)
        tasks = [t for t in self.store.tasks(thread_id, 100)
                 if not current or t["id"] != current["id"]]
        if found is not None:
            order = {number: place for place, number in enumerate(found)}
            tasks = sorted((t for t in tasks if t["id"] in order),
                           key=lambda t: (t["thread_id"] != thread_id, order[t["id"]]))
        named = {int(n) for n in re.findall(r"\bt-0*(\d+)\b", text, re.IGNORECASE)}
        tasks.sort(key=lambda t: t["id"] not in named)
        choices = []
        for task in tasks[:3]:
            suffix = "" if task["thread_id"] == thread_id else " (other thread)"
            label = f"t-{task['id']:03d} · {task['title'] or task['repo']}"
            choices.append((task["id"], label[:80 - len(suffix)] + suffix))
        return choices

    def _use(self, thread_id, repo):
        if repo != self.store.thread(thread_id)["repo"]:
            self._park(thread_id)
            self.store.set_thread(thread_id, "repo", repo)

    async def _ensure_task(self, thread_id, text=None, ask_later=False):
        """The thread's task folder. A project named in the request wins."""
        names = self.workspaces.names()
        repo = (named_project(text, names) or self.store.thread(thread_id)["repo"]
                or (names[0] if len(names) == 1 else None))
        if not repo and "scratch" in names and re.search(r"(~|/home/\w+|/Users/\w+)/", text or ""):
            repo = "scratch"  # work on a path outside the projects
        if not repo and ask_later and "scratch" in names:
            repo = "scratch"  # somewhere to wait while the harness asks
            self.store.put(thread_id, "unchosen", {"request": text})
        if not repo:
            raise NeedProject()
        self._use(thread_id, repo)
        task = self.store.open_task(thread_id)
        if task is not None and task["base"] is not None:
            return task
        task_id = task["id"] if task else self.store.new_task(thread_id, repo)
        self.store.set_base(task_id, await self.workspaces.prepare(task_id, repo))
        return self.store.open_task(thread_id)

    def _park(self, thread_id):
        task = self.store.open_task(thread_id)
        if task is not None:
            self.store.close_task(task["id"], "parked")

    def _reopen(self, thread_id, task):
        current = self.store.open_task(thread_id)
        if current is None or current["id"] != task["id"]:
            self._park(thread_id)
            self.store.reopen(task["id"])
        self.store.set_thread(thread_id, "repo", task["repo"])
        return self.store.open_task(thread_id)

    async def task_complete(self, thread_id, progress=silent):
        async def work():
            name, task = self.active(thread_id), self.store.open_task(thread_id)
            if task is None or task["base"] is None:
                return [self._notice("No open task here.")]
            summary = ""
            if name != DEFAULT:
                summary = await self._brief(thread_id, name, progress)
            await self._outside(task, progress)
            task = self.store.open_task(thread_id)
            stat = await self.workspaces.commit(task["id"], task["base"])
            branch = ""
            if stat:
                branch = await self.workspaces.publish(task["id"], task["repo"])
            label = f"t-{task['id']:03d}"
            where = (f"Branch {branch} is in {task['repo']}, ready for you to merge."
                     if branch else
                     "Nothing to merge: the project folder is unchanged. Edits made elsewhere over "
                     "SSH are live already and aren't counted here.")
            self.store.add_note(thread_id, DEFAULT,
                                f"Task {label} completed. {where}\n{summary}\n{stat}")
            self.store.close_task(task["id"], "done", summary)
            self.log(thread=thread_id, event="completed", harness=name, task=label,
                     title=task["title"], changed=bool(stat))
            attachments.discard(self.files_dir / label)
            attachments.discard(self.shelf(thread_id, DEFAULT))
            self.store.set_thread(thread_id, "active", DEFAULT)
            self.store.set_thread(thread_id, "repo", None)
            return [self._notice(f"↩️ Back with Hermes. {label} done. {where}\n{summary}".strip())]

        return await self._guard(thread_id, work, what="/task-complete")

    async def route_back(self, thread_id, wanted, progress=silent):
        """The user agreed: leave this task open and have Hermes look for the other one."""
        self.forget_question(thread_id)
        number = re.fullmatch(r"t-0*(\d+)", wanted)
        here = self.store.open_task(thread_id)
        self.store.set_thread(thread_id, "active", DEFAULT)
        if number:
            return await self.resume(thread_id, int(number.group(1)))

        async def work():
            others = [f"t-{t['id']:03d} · {t['repo']} · {t['title'] or 'no description'}"
                      + (f" · {t['summary']}"[:400] if t["summary"] else "")
                      for t in self.store.tasks(thread_id)
                      if not here or t["id"] != here["id"]]
            if not others:
                return [self._notice("Back with Hermes. There are no other tasks here.")]
            self.store.add_note(thread_id, DEFAULT, "Earlier tasks in this thread:\n"
                                                    + "\n".join(others))
            reply = await self._turn(
                thread_id, DEFAULT,
                f"I want to pick back up: {wanted}. Which earlier task was that? If one matches, "
                "name it and tell me to say 'pick up t-<number>'. If none does, say so.", progress)
            return [Reply(DEFAULT, SUGGESTION.sub("", reply).strip())]

        return await self._guard(thread_id, work)

    async def resume(self, thread_id, number=None):
        """Pick a task back up, with the harness and conversation it had."""
        async def work():
            task = number and self.store.task(thread_id, number)
            if not task or task["base"] is None:
                lines = [f"t-{t['id']:03d} · {t['repo']} · {t['state']}"
                         + (f" · {t['title'][:60]}" if t["title"] else "")
                         for t in self.store.tasks(thread_id)]
                listing = "\n".join(lines) or "none yet"
                return [self._notice(f"Tasks here (say \"pick up t-<number>\" or use /resume):\n{listing}")]
            source = task["thread_id"]
            if source != thread_id:
                if self.busy(source):
                    return [self._notice("That task is being worked on in another thread. Try "
                                         "again when it has finished.")]
                there = self.store.open_task(source)
                if there and there["id"] == task["id"]:
                    self.store.set_thread(source, "active", DEFAULT)
                    self.store.set_thread(source, "repo", None)
                self.store.move_task(task["id"], source, thread_id)
                task = self.store.task(thread_id, task["id"])
            self._reopen(thread_id, task)
            harness = self.store.last_harness(self._key(thread_id, "opencode")) or DEFAULT
            self.store.set_thread(thread_id, "active", harness)
            had = (f"{self.label(harness)} has its earlier conversation." if harness != DEFAULT
                   else "No saved conversation; transfer to a harness to continue.")
            return [self._notice(f"⏯️ Picked up t-{task['id']:03d} · {task['repo']}. {had}")]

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
            test = test["test"] if isinstance(test, dict) else test
            return [self._notice(f"📁 Project: {name}" + (f" · tests: {test}" if test else ""))]

        return await self._guard(thread_id, work)

    async def _settle_project(self, thread_id, text):
        """The first message after the harness asked. A project named there is opened.

        Returns the text to send, with the request it was handed if the project changed."""
        waiting = self.store.take(thread_id, "unchosen")
        project = named_project(text, self.workspaces.names()) if waiting else None
        if not project or project == self.store.thread(thread_id)["repo"]:
            return text
        empty = self.store.open_task(thread_id)
        if empty:  # the placeholder never held work, so keep it out of your task list
            self.store.set_base(empty["id"], None)
        self._use(thread_id, project)
        await self._ensure_task(thread_id)
        # A new folder means a new conversation, which has to make sense on its own.
        request = waiting.get("request")
        if request:
            return f"{request}\n(Project: {project}. The user added: {text})"
        if len(text.split()) <= 4:  # only the project's name, nothing to do yet
            return CHECK_IN.format(ask="ask what to work on")
        return text
