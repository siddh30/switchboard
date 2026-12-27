"""Each task works in its own clone. Your repository only receives a branch."""

import asyncio
import re
import shutil
from pathlib import Path

from . import sandbox

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
GIT = "git -c user.name=Switchboard -c user.email=switchboard@localhost"


async def git(*args, cwd):
    """Host-side git. Only run it in your own repositories, never inside a task clone."""
    process = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    output, _ = await process.communicate()
    if process.returncode:
        raise RuntimeError(output.decode(errors="replace")[-600:])
    return output.decode().strip()


class Workspaces:
    def __init__(self, projects, data):
        self.projects = Path(projects).expanduser()
        self.tasks = Path(data).expanduser() / "tasks"

    @property
    def root(self):
        return str(self.projects)

    def names(self):
        if not self.projects.is_dir():
            return []
        return sorted(p.name for p in self.projects.iterdir() if (p / ".git").exists())

    async def create_project(self, name):
        path = self.projects / name
        if not NAME.match(name) or path.exists():
            raise ValueError("Pick a new name using letters, digits, dot, dash or underscore.")
        path.mkdir(parents=True)
        await git("init", "-q", "-b", "main", cwd=path)
        await git("-c", "user.name=Switchboard", "-c", "user.email=switchboard@localhost",
                  "commit", "-q", "--allow-empty", "-m", "Start", cwd=path)

    def path(self, task_id):
        return self.tasks / f"t-{task_id:03d}"

    def branch(self, task_id):
        return f"agent/t-{task_id:03d}"

    async def prepare(self, task_id, repo):
        """Clone once, on the task's branch. Returns the starting commit."""
        path = self.path(task_id)
        self.tasks.mkdir(parents=True, exist_ok=True)
        source = self.projects / repo
        try:
            base = await git("rev-parse", "--verify", "-q", "HEAD", cwd=source)
        except RuntimeError:
            raise RuntimeError(f"{repo} has no commits yet. Make one first.") from None
        # A task with no starting commit never ran, so a leftover folder is safe to redo.
        shutil.rmtree(path, ignore_errors=True)
        await git("clone", "-q", "--no-hardlinks", str(source), str(path), cwd=self.tasks)
        # Written before any harness has touched the clone.
        with open(path / ".git" / "info" / "exclude", "a") as exclude:
            exclude.write("__pycache__/\n*.pyc\n.pytest_cache/\nnode_modules/\n.venv/\n")
        await self.inside(task_id, f"git checkout -q -b {self.branch(task_id)}")
        return base

    async def inside(self, task_id, script, timeout=900):
        """Run a script in a container with no network. Returns its output."""
        code, output = await sandbox.run(["sh", "-c", script], self.path(task_id),
                                         network=False, timeout=timeout)
        if code:
            raise RuntimeError(output[-1500:])
        return output.strip()

    async def commit(self, task_id, base):
        """Commit whatever the harness left behind and describe the branch."""
        return await self.inside(
            task_id, f"git add -A && {{ git diff --cached --quiet || {GIT} commit -qm "
                     f"'t-{task_id:03d}: agent changes'; }} && git diff --stat {base} HEAD")

    async def test(self, task_id, command):
        code, output = await sandbox.run(["sh", "-c", command], self.path(task_id),
                                         network=False, timeout=900)
        return code == 0, output[-1200:].strip()

    async def publish(self, task_id, repo):
        """Copy the task branch into your repository, without touching your checkout."""
        branch = self.branch(task_id)
        await git("fetch", "-q", "--no-tags", str(self.path(task_id)),
                  f"+{branch}:{branch}", cwd=self.projects / repo)
        return branch
