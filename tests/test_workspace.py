"""Real git, with the container stood in for by a local shell."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from switchboard import sandbox
from switchboard.workspace import Workspaces


def sh(cwd, script):
    return subprocess.run(["sh", "-c", script], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


ME = "git -c user.name=me -c user.email=me@example.com"


class WorkspaceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(tempfile.mkdtemp())
        self.repo = root / "projects" / "demo"
        self.repo.mkdir(parents=True)
        sh(self.repo, f"git init -q -b main && echo one > a.txt && git add -A && {ME} commit -qm one")

        async def run(command, work, timeout=600, source=None, **_):
            script = command[-1].replace("/source", str(source)) if source else command[-1]
            done = subprocess.run(["sh", "-c", script], cwd=work, capture_output=True, text=True)
            return done.returncode, done.stdout + done.stderr

        patch = mock.patch.object(sandbox, "run", run)
        patch.start()
        self.addCleanup(patch.stop)
        self.spaces = Workspaces(root / "projects", root / "data")
        self.base = await self.spaces.prepare(1, "demo")
        self.work = self.spaces.path(1)

    async def agent_writes(self, name, text):
        (self.work / name).write_text(text)
        await self.spaces.commit(1, self.base)

    def i_commit_on(self, branch, name, text):
        sh(self.repo, f"git checkout -q {branch} && echo {text} > {name} && git add -A && "
                      f"{ME} commit -qm mine && git checkout -q main")

    async def test_setup_runs_first_and_its_failure_is_reported(self):
        passed, _ = await self.spaces.test(1, {"setup": "echo ready > dep", "test": "cat dep"})
        self.assertTrue(passed)
        passed, output = await self.spaces.test(1, {"setup": "echo no; exit 1", "test": "true"})
        self.assertFalse(passed)
        self.assertIn("install dependencies", output)

    async def test_publishing_never_overwrites_your_commits(self):
        await self.agent_writes("agent.txt", "x")
        self.assertEqual(await self.spaces.publish(1, "demo"), "agent/t-001")
        self.i_commit_on("agent/t-001", "mine.txt", "keep")
        await self.agent_writes("agent.txt", "y")
        self.assertEqual(await self.spaces.publish(1, "demo"), "agent/t-001-2")
        self.assertEqual(sh(self.repo, "git show agent/t-001:mine.txt"), "keep")

    async def test_your_commits_are_picked_up(self):
        await self.agent_writes("agent.txt", "x")
        await self.spaces.publish(1, "demo")
        self.i_commit_on("agent/t-001", "mine.txt", "keep")
        self.i_commit_on("main", "b.txt", "two")
        note, base = await self.spaces.outside(1, "demo", self.base)
        self.assertIn("mine.txt", note)
        self.assertEqual((self.work / "b.txt").read_text().strip(), "two")
        self.assertEqual(base, sh(self.repo, "git rev-parse main"))
        self.assertEqual(await self.spaces.publish(1, "demo"), "agent/t-001")
        self.assertEqual((await self.spaces.outside(1, "demo", base))[0], "")  # nothing sticks

    async def test_a_conflict_leaves_both_sides_alone(self):
        await self.agent_writes("a.txt", "agent\n")
        self.i_commit_on("main", "a.txt", "mine")
        note, _ = await self.spaces.outside(1, "demo", self.base)
        self.assertIn("conflict", note.lower())
        self.assertEqual((self.work / "a.txt").read_text(), "agent\n")

    async def test_uncommitted_edits_are_reported_not_taken(self):
        (self.repo / "a.txt").write_text("half done\n")
        note, _ = await self.spaces.outside(1, "demo", self.base)
        self.assertIn("half done", note)
        self.assertEqual((self.work / "a.txt").read_text().strip(), "one")


if __name__ == "__main__":
    unittest.main()
