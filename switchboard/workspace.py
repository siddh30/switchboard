"""Each task works in its own clone. Your repository only receives a branch."""

import asyncio
import re
import shutil
from pathlib import Path

from . import sandbox

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
GIT = "git -c user.name=Switchboard -c user.email=switchboard@localhost"
# Installs what the project declares, inside the task folder. Lock files are not rewritten.
SETUP = """set -e
export UV_LINK_MODE=copy
venv() { [ -d .venv ] || uv venv -q --system-site-packages --python /usr/bin/python3 .venv; }
if [ -f uv.lock ]; then venv; uv sync -q --frozen
elif [ -f requirements.txt ]; then venv; uv pip install -q --python .venv -r requirements.txt
elif [ -f pyproject.toml ]; then venv; uv pip install -q --python .venv -r pyproject.toml
fi
if [ -f package.json ]; then npm install --silent --no-save --no-audit --no-fund; fi
"""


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
            exclude.write("__pycache__/\n*.pyc\n.pytest_cache/\nnode_modules/\n.venv/\n"
                          "*.egg-info/\n")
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

    async def test(self, task_id, spec):
        """Install dependencies (with network), then test (without).

        spec is a command, or {"test": ..., "setup": ...} to install your own way."""
        spec = {"test": spec} if isinstance(spec, str) else spec
        code, output = await sandbox.run(["sh", "-c", spec.get("setup", SETUP)],
                                         self.path(task_id), timeout=900)
        if code:
            return False, f"Couldn't install dependencies:\n{output[-1200:].strip()}"
        script = 'export PATH="$PWD/.venv/bin:$PATH"\n' + spec["test"]
        code, output = await sandbox.run(["sh", "-c", script], self.path(task_id),
                                         network=False, timeout=900)
        return code == 0, output[-1200:].strip()

    async def outside(self, task_id, repo, base):
        """Bring in what changed in your repository since the harness last looked.

        Returns (what to tell the harness, the task's new base). Nothing is remembered:
        it is worked out from the two histories every time."""
        source, branch = self.projects / repo, self.branch(task_id)
        script = f"""
git add -A && {{ git diff --cached --quiet || {GIT} commit -qm 't-{task_id:03d}: agent changes'; }} || exit 1
before=$(git rev-parse HEAD)
base={base}
merge() {{
  git merge-base --is-ancestor $1 HEAD && return 0
  {GIT} merge -q --no-edit $1 >/dev/null 2>&1 && return 0
  echo "CONFLICT in $(git diff --name-only --diff-filter=U | tr '\\n' ' ')with your $2, not merged:"
  git merge --abort
  git diff --stat HEAD...$1
  return 1
}}
if git fetch -q --no-tags /source {branch} 2>/dev/null; then merge $(git rev-parse FETCH_HEAD) {branch}; fi
git fetch -q --no-tags /source HEAD || exit 1
head=$(git rev-parse FETCH_HEAD)
# Only if your branch moved forward; a different branch checked out is left alone.
if git merge-base --is-ancestor $base $head && merge $head 'current branch'; then base=$head; fi
if [ $before != $(git rev-parse HEAD) ]; then
  echo "Merged into your folder:"
  git log --no-merges --oneline $before..HEAD | head -20
  git diff --stat $before HEAD | tail -20
fi
echo "BASE $base"
"""
        code, output = await sandbox.run(["sh", "-c", script], self.path(task_id),
                                         network=False, timeout=300, source=source)
        if code:
            raise RuntimeError(output[-1500:])
        lines = output.strip().splitlines()
        base = lines.pop().removeprefix("BASE ")
        note = "\n".join(lines)
        dirty = await git("status", "--porcelain", cwd=source)
        if dirty:
            diff = await git("diff", "HEAD", cwd=source)
            note += ("\nUncommitted edits in the user's own checkout (not in your folder):\n"
                     f"{dirty[:600]}\n{diff[:3000]}")
        return note.strip(), base

    async def publish(self, task_id, repo):
        """Copy the task branch into your repository, without touching your checkout.

        A branch with commits of yours is never overwritten: the work goes beside it."""
        branch = self.branch(task_id)
        for name in [branch] + [f"{branch}-{n}" for n in range(2, 10)]:
            try:
                # No "+": git refuses anything that would drop commits.
                await git("fetch", "-q", "--no-tags", str(self.path(task_id)),
                          f"{branch}:{name}", cwd=self.projects / repo)
                return name
            except RuntimeError as error:
                failure = error
        raise failure
