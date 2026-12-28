import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import discord

from switchboard import bot
from switchboard.adapters import (Codex, HarnessError, OpenCode, OpenHands, Result,
                                  Steering)
from switchboard.review import Review
from switchboard.store import Store
from switchboard.valve import Reply, Valve, named_project

T = "thread-1"


class Fake:
    def __init__(self, name, sandboxed=True, read_only=False):
        self.name, self.label = name, name.title()
        self.sandboxed, self.read_only = sandboxed, read_only
        self.prompts, self.up, self.reply = [], True, None

    async def ready(self):
        return self.up

    async def run(self, session_id, prompt, work, progress, run_name, **files):
        self.prompts.append((session_id, prompt))
        return Result(self.reply or f"{self.name} did it", session_id or f"{self.name}-1")


class FakeSpaces:
    root = "/projects"
    changed = ""

    async def outside(self, task_id, repo, base):
        return self.changed, base

    def __init__(self):
        self.published, self.stat = [], "calc.py | 2 +-"

    def names(self):
        return ["demo", "scratch"]

    def path(self, task_id):
        return Path(f"/tmp/t-{task_id}")

    def branch(self, task_id):
        return f"agent/t-{task_id:03d}"

    async def prepare(self, task_id, repo):
        return "abc123"

    async def commit(self, task_id, base):
        return self.stat

    async def test(self, task_id, command):
        return False, "1 failed"

    async def publish(self, task_id, repo):
        self.published.append(task_id)
        return self.branch(task_id)


class ValveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, self.spaces = Store(), FakeSpaces()
        self.a = {"hermes": Fake("hermes", sandboxed=False), "opencode": Fake("opencode"),
                  "codex": Fake("codex", read_only=True), "openhands": Fake("openhands")}
        self.valve = Valve(self.store, self.a, self.spaces, tests={"demo": "pytest"})

    async def code(self):
        await self.valve.choose_repo(T, "demo")
        return (await self.valve.transfer(T, "opencode"))[0].text

    async def test_asks_and_carries_on_from_a_plain_answer(self):
        self.spaces.names = lambda: ["demo", "spark-hub"]
        reply = (await self.valve.transfer(T, "opencode"))[0].text
        self.assertIn("Which project", reply)
        self.assertEqual(self.valve.active(T), "hermes")
        await self.valve.message(T, "the demo one please")
        self.assertEqual(self.valve.active(T), "opencode")

    async def test_an_unrelated_answer_goes_to_hermes(self):
        self.spaces.names = lambda: ["demo", "spark-hub"]
        await self.valve.transfer(T, "opencode")
        self.assertEqual((await self.valve.message(T, "never mind"))[0].speaker, "hermes")
        await self.valve.message(T, "demo")
        self.assertEqual(self.valve.active(T), "hermes")

    async def test_project_comes_from_the_request(self):
        await self.valve.transfer(T, "opencode", task_text="Fix tests in my demo repo")
        self.assertEqual(self.store.thread(T)["repo"], "demo")
        self.assertEqual(self.valve.active(T), "opencode")

    async def test_only_open_harness_receives(self):
        await self.code()
        await self.valve.message(T, "fix it")
        self.assertEqual(len(self.a["opencode"].prompts), 1)
        self.assertEqual(self.a["hermes"].prompts, [])

    async def test_context_is_background_for_the_next_harness(self):
        await self.valve.message(T, "login is broken")
        self.assertIn("with context", await self.code())
        await self.valve.message(T, "go")
        self.assertIn("Summary from Hermes", self.a["opencode"].prompts[0][1])

    async def test_fresh_has_no_context_and_new_session(self):
        await self.code()
        await self.valve.message(T, "secret")
        await self.valve.transfer(T, "codex", fresh=True)
        await self.valve.message(T, "review")
        session, prompt = self.a["codex"].prompts[0]
        self.assertIsNone(session)
        self.assertNotIn("Summary from", prompt)

    async def test_failed_tests_are_reported_and_passed_back(self):
        await self.code()
        replies = await self.valve.message(T, "fix")
        self.assertIn("Tests failed", replies[-1].text)
        await self.valve.message(T, "again")
        self.assertIn("1 failed", self.a["opencode"].prompts[-1][1])

    async def test_task_complete_publishes_and_returns(self):
        await self.code()
        await self.valve.message(T, "fix")
        reply = (await self.valve.task_complete(T))[0].text
        self.assertIn("agent/t-001", reply)
        self.assertEqual((self.valve.active(T), self.spaces.published), ("hermes", [1]))
        await self.valve.message(T, "what happened?")
        self.assertIn("Task t-001 completed", self.a["hermes"].prompts[-1][1])

    async def test_reset_keeps_task_and_session(self):
        await self.code()
        await self.valve.message(T, "fix")
        await self.valve.reset_harness(T)
        self.assertIsNotNone(self.store.open_task(T))
        self.assertIsNotNone(self.store.session(f"{T}#{self.store.open_task(T)['id']}", "opencode"))

    async def test_reset_session_forgets_only_the_open_harness(self):
        await self.valve.message(T, "hi")
        await self.code()
        await self.valve.message(T, "fix")
        await self.valve.reset_session(T)
        self.assertIsNone(self.store.session(f"{T}#{self.store.open_task(T)['id']}", "opencode"))
        self.assertIsNotNone(self.store.session(T, "hermes"))
        self.assertEqual(self.valve.active(T), "opencode")

    async def test_a_request_about_a_path_needs_no_project(self):
        await self.valve.transfer(T, "opencode", task_text="Edit ~/projects/mini/hub/server.py")
        self.assertEqual(self.store.thread(T)["repo"], "scratch")
        self.assertEqual(self.valve.active(T), "opencode")

    async def test_transfers_first_and_lets_the_harness_ask(self):
        [notice] = await self.valve.transfer(T, "opencode", task_text="Remove the footer")
        self.assertEqual(self.valve.active(T), "opencode")
        await self.valve.message(T, notice.then, read=False)
        asked = self.a["opencode"].prompts[-1][1]
        self.assertIn("Remove the footer", asked)
        self.assertIn("Only if you cannot, ask which project", asked)
        await self.valve.message(T, "the demo one")
        self.assertEqual(self.store.thread(T)["repo"], "demo")
        self.assertIn("Remove the footer\n(Project: demo.", self.a["opencode"].prompts[-1][1])
        self.assertEqual([t["repo"] for t in self.store.tasks(T)], ["demo"])

    async def test_the_harness_speaks_even_with_nothing_to_go_on(self):
        await self.valve.choose_repo(T, "demo")
        [notice] = await self.valve.transfer(T, "opencode")
        self.assertIn("ask what to work on", notice.then)
        self.assertNotIn("demo", notice.then + notice.text)

    async def test_reset_thread_keeps_older_tasks_for_hermes(self):
        await self.code()
        await self.valve.message(T, "add a parser")
        old = self.store.open_task(T)["id"]
        await self.valve.task_complete(T)
        await self.code()
        await self.valve.message(T, "add a licence")
        new = self.store.open_task(T)["id"]
        await self.valve.reset_thread(T)

        async def past(context, text):
            return "PAST"

        async def recall(records, text):
            return [old]

        await self.valve.message(T, "hi")
        self.assertNotIn("add a parser", self.a["hermes"].prompts[-1][1])  # a clean start
        self.valve.intent, self.valve.recall = past, recall
        self.assertIsNotNone(self.store.session(f"{T}#{old}", "opencode"))
        self.assertIsNone(self.store.session(f"{T}#{new}", "opencode"))
        await self.valve.message(T, "what have we done?")
        told = self.a["hermes"].prompts[-1][1]
        self.assertIn("add a parser", told)
        self.assertIn("saved Opencode conversation", told)
        self.assertNotIn("add a licence", told)

    async def test_unreachable_harness_leaves_pipe_alone(self):
        self.a["codex"].up = False
        await self.valve.choose_repo(T, "demo")
        self.assertIn("still with Hermes", (await self.valve.transfer(T, "codex"))[0].text)
        self.assertEqual(self.valve.active(T), "hermes")

    async def test_hermes_suggests_but_does_not_switch(self):
        self.a["hermes"].reply = "That is coding.\nSUGGEST: opencode | Fix the login bug"
        reply = (await self.valve.message(T, "fix login"))[0]
        self.assertEqual(reply.suggestion, ("opencode", "Fix the login bug"))
        self.assertNotIn("SUGGEST", reply.text)
        self.assertEqual(self.valve.active(T), "hermes")

    def reads(self, **labels):
        """Stand in for the model: label messages containing a word."""
        async def intent(context, text):
            return next((label for word, label in labels.items() if word in text), "CHAT")

        self.valve.intent = intent

    async def test_offers_a_transfer_when_the_message_asks_for_code(self):
        self.reads(fix="CODE")
        self.a["hermes"].reply = "Sure."
        reply = (await self.valve.message(T, "fix the tests in demo"))[0]
        self.assertEqual(reply.suggestion, ("opencode", "fix the tests in demo"))
        self.assertIsNone((await self.valve.message(T, "what did you review?"))[0].suggestion)

    async def test_a_handed_over_task_starts_straight_away(self):
        await self.valve.choose_repo(T, "demo")
        notice = (await self.valve.transfer(T, "opencode", task_text="fix the tests"))[0]
        self.assertEqual(notice.then, "fix the tests")

    async def test_a_finished_task_does_not_leak_into_the_next(self):
        await self.valve.choose_repo(T, "demo")
        await self.valve.message(T, "hello")
        await self.valve.transfer(T, "opencode")
        await self.valve.task_complete(T)
        self.assertIsNone(self.valve.store.thread(T)["repo"])

    async def test_each_task_keeps_its_own_harness_session(self):
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        await self.valve.message(T, "work")
        first = self.valve.store.open_task(T)["id"]
        session = self.valve.store.session(f"{T}#{first}", "opencode")
        await self.valve.task_complete(T)
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        second = self.valve.store.open_task(T)["id"]
        self.assertIsNone(self.valve.store.session(f"{T}#{second}", "opencode"))
        await self.valve.resume(T, first)
        self.assertEqual(self.valve.active(T), "opencode")
        self.assertEqual(self.valve.store.session(f"{T}#{first}", "opencode"), session)

    async def test_only_hermes_offers_earlier_tasks_and_you_choose(self):
        self.reads(licence="RESUME")
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        await self.valve.message(T, "work")
        first = self.valve.store.open_task(T)["id"]
        await self.valve.task_complete(T)
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "codex")
        inside = (await self.valve.message(T, "the licence item"))[0]
        self.assertEqual((inside.speaker, inside.tasks), ("codex", None))
        await self.valve.reset_harness(T)
        offer = (await self.valve.message(T, "back to the licence"))[0]
        self.assertEqual(offer.tasks[0][0], first)
        self.assertEqual(self.valve.active(T), "hermes")  # offered, not switched
        sent = (await self.valve.message(T, "back to the licence", read=False))[0]
        self.assertEqual(sent.speaker, "hermes")

    async def test_unrelated_request_asks_before_going_to_hermes(self):
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        await self.valve.message(T, "tidy the readme")
        here = self.valve.store.open_task(T)["id"]
        self.a["opencode"].reply = "I don't see that here.\nCHECK_HERMES: the migration"
        reply = (await self.valve.message(T, "back to the migration"))[0]
        self.assertEqual((reply.route_back, self.valve.active(T)), ("the migration", "opencode"))
        self.assertNotIn("CHECK_HERMES", reply.text)
        await self.valve.message(T, "yes")
        self.assertEqual(self.valve.active(T), "hermes")
        self.assertEqual(self.valve.store.open_task(T)["id"], here)

    async def test_attachments_stay_with_the_task_until_it_is_completed(self):
        inbox = Path(tempfile.mkdtemp())
        note = inbox / "7-1-error.log"
        note.write_text("boom on line 3")
        await self.valve.message(T, "what is this?", files=[note])
        self.assertIn("boom on line 3", self.a["hermes"].prompts[-1][1])
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode", task_text="fix it")
        await self.valve.message(T, "fix it")
        self.assertIn("boom on line 3", self.a["opencode"].prompts[-1][1])
        folder = self.valve.shelf(T, "opencode")
        await self.valve.message(T, "look again")  # still there, not pasted twice
        self.assertIn("/attach/7-1-error.log", self.a["opencode"].prompts[-1][1])
        self.assertNotIn("boom", self.a["opencode"].prompts[-1][1])
        await self.valve.task_complete(T)
        self.assertFalse(folder.exists())

    async def test_long_documents_are_read_from_the_file(self):
        big = Path(tempfile.mkdtemp()) / "7-2-big.txt"
        big.write_text("page\n" * 50_000)
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        await self.valve.message(T, "read this", files=[big])
        prompt = self.a["opencode"].prompts[-1][1]
        self.assertIn("Search it first", prompt)
        self.assertLess(len(prompt), 5_000)

    async def test_a_harness_without_steering_is_restarted_with_the_new_message(self):
        self.valve.settle = 0
        adapter = self.a["hermes"]
        normal, calls = adapter.run, []

        async def slow_first(session_id, prompt, *args, **files):
            calls.append(prompt)
            if len(calls) == 1:
                await asyncio.sleep(60)
            return await normal(session_id, prompt, *args, **files)

        adapter.run = slow_first
        first = asyncio.ensure_future(self.valve.message(T, "plan a trip"))
        await asyncio.sleep(0.01)
        self.assertTrue((await self.valve.message(T, "make it in May"))[0].ack)
        replies = await asyncio.wait_for(first, 5)
        self.assertEqual((len(replies), replies[0].then, len(calls)), (1, None, 2))
        self.assertIn("plan a trip", calls[1])
        self.assertIn("make it in May", calls[1])

    async def test_a_steerable_harness_gets_instructions_while_it_works(self):
        release, adapter = asyncio.Event(), self.a["opencode"]
        normal, seen = adapter.run, []
        adapter.steers = True

        async def slow(*args, steering=None, **files):
            await release.wait()
            seen.extend(steering.unread())
            steering.waiting.pop(1)  # it read the first, the second came too late
            return await normal(*args, **files)

        adapter.run = slow
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        turn = asyncio.ensure_future(self.valve.message(T, "fix it"))
        await asyncio.sleep(0.01)
        self.assertTrue((await self.valve.message(T, "not the tests"))[0].ack)
        await self.valve.message(T, "and add docs")
        release.set()
        self.assertEqual((await turn)[-1].then, "and add docs")
        self.assertEqual(seen, ["not the tests", "and add docs"])

    async def test_a_running_step_is_finished_before_the_restart(self):
        self.valve.settle = 0
        adapter, release = self.a["hermes"], asyncio.Event()
        normal, calls, finished = adapter.run, [], []

        async def with_a_step(session_id, prompt, *args, steps=None, **files):
            calls.append(prompt)
            if len(calls) == 1:
                steps.started("1", "sleep 60")
                await release.wait()
                finished.append(True)
                steps.ended("1", "slept fine")
                await asyncio.sleep(60)
            return await normal(session_id, prompt, *args, **files)

        adapter.run = with_a_step
        turn = asyncio.ensure_future(self.valve.message(T, "run it"))
        await asyncio.sleep(0.01)
        await self.valve.message(T, "also report the time")
        await asyncio.sleep(0.3)
        self.assertEqual(len(calls), 1)  # the command is left running
        release.set()
        await asyncio.wait_for(turn, 5)
        self.assertTrue(finished)
        self.assertIn("result: slept fine", calls[1])

    async def test_an_urgent_message_cuts_a_running_step_short(self):
        self.valve.settle = 0
        self.reads(wrong="INTERRUPT")
        adapter = self.a["hermes"]
        normal, calls = adapter.run, []

        async def stuck(session_id, prompt, *args, steps=None, **files):
            calls.append(prompt)
            if len(calls) == 1:
                steps.started("1", "rm -rf build")
                await asyncio.sleep(60)
            return await normal(session_id, prompt, *args, **files)

        adapter.run = stuck
        turn = asyncio.ensure_future(self.valve.message(T, "clean up"))
        await asyncio.sleep(0.01)
        self.assertTrue((await self.valve.message(T, "wrong folder!"))[0].urgent)
        await asyncio.wait_for(turn, 5)
        self.assertIn("do not run the stopped step again", calls[1])

    async def test_outside_changes_are_told_to_the_harness_once(self):
        await self.valve.choose_repo(T, "demo")
        await self.valve.transfer(T, "opencode")
        self.spaces.changed = "Merged into your folder:\nabc123 my own fix"
        await self.valve.message(T, "carry on")
        self.assertIn("my own fix", self.a["opencode"].prompts[-1][1])
        await self.valve.message(T, "and again")
        self.assertNotIn("my own fix", self.a["opencode"].prompts[-1][1])

    def test_spoken_project_names_match(self):
        self.assertEqual(named_project("clean up Spark Hub", ["demo", "spark-hub"]), "spark-hub")

    async def test_delegate_stays_with_hermes(self):
        await self.valve.choose_repo(T, "demo")
        await self.valve.delegate(T, "codex", "review it")
        self.assertEqual(self.valve.active(T), "hermes")
        await self.valve.message(T, "and?")
        self.assertIn("Codex was asked", self.a["hermes"].prompts[-1][1])

    async def test_stop_cancels(self):
        async def slow(*_, **__):
            await asyncio.sleep(30)

        self.a["hermes"].run = slow
        running = asyncio.create_task(self.valve.message(T, "hi"))
        await asyncio.sleep(0.01)
        self.valve.stop(T)
        self.assertIn("Stopped", (await running)[0].text)

    async def test_harness_error_is_shown(self):
        async def boom(*_, **__):
            raise HarnessError("model down")

        self.a["hermes"].run = boom
        with self.assertLogs("switchboard.valve"):
            self.assertIn("model down", (await self.valve.message(T, "hi"))[0].text)


class RestartTest(unittest.IsolatedAsyncioTestCase):
    """A new Valve on the same database stands in for a restarted bot."""

    def valve(self):
        adapters = {"hermes": Fake("hermes", sandboxed=False), "opencode": Fake("opencode")}
        return Valve(self.store, adapters, FakeSpaces(), files_dir=self.files)

    def setUp(self):
        self.store, self.files = Store(), Path(tempfile.mkdtemp())

    async def test_says_what_was_cut_off_and_runs_nothing(self):
        first = self.valve()

        async def hang(*_, **__):
            await asyncio.sleep(30)

        first.adapters["hermes"].run = hang
        running = asyncio.create_task(first.message("1", "plan my week"))
        await asyncio.sleep(0.01)
        first.queue("1", "and Sunday too")
        second = self.valve()
        [(thread, notice)] = second.recover()
        self.assertEqual(thread, "1")
        self.assertIn("plan my week", notice)
        self.assertIn("and Sunday too", notice)
        self.assertEqual(second.adapters["hermes"].prompts, [])
        self.assertEqual(second.recover(), [])
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    async def test_a_finished_turn_leaves_nothing_to_report(self):
        await self.valve().message("1", "hi")
        self.assertEqual(self.valve().recover(), [])

    async def test_a_pending_project_question_survives(self):
        first = self.valve()
        first.workspaces.names = lambda: ["demo", "spark-hub"]
        await first.transfer("1", "opencode")
        second = self.valve()
        await second.message("1", "the demo one")
        self.assertEqual(second.active("1"), "opencode")

    async def test_the_check_with_hermes_question_survives(self):
        first = self.valve()
        await first.choose_repo("1", "demo")
        await first.transfer("1", "opencode")
        first.adapters["opencode"].reply = "Not in this task.\nCHECK_HERMES: the invoices"
        await first.message("1", "pick up the invoices")
        second = self.valve()
        await second.message("1", "no")
        self.assertEqual(second.adapters["opencode"].prompts, [])


class ButtonTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_set_of_buttons_outlives_a_restart(self):
        client = bot.Switchboard(Valve(Store(), {}, FakeSpaces()), {1}, set())
        saved = [("offer", ["codex", "review it"]), ("back", ["invoices"]),
                 ("pick", [[[3, "t-003 · fix"]], "go on"]), ("review", ["- a rule"])]
        for number, (kind, data) in enumerate(saved, 1):
            client.valve.store.keep_buttons(number, kind, data)
        for _, kind, data in client.valve.store.buttons():
            self.assertTrue(client.view(kind, data).is_persistent(), kind)
        self.assertTrue(bot.StopNow(client).is_persistent())


class ResetThreadTest(unittest.IsolatedAsyncioTestCase):
    async def test_forgets_every_harness_and_keeps_tasks_and_pins(self):
        store = Store()
        adapters = {"hermes": Fake("hermes", sandboxed=False), "opencode": Fake("opencode")}
        valve = Valve(store, adapters, FakeSpaces(), files_dir=tempfile.mkdtemp())
        await valve.message("1", "hi")
        await valve.choose_repo("1", "demo")
        await valve.transfer("1", "opencode")
        await valve.message("1", "fix it")
        task = store.open_task("1")["id"]

        def message(pinned=False, system=False):
            return mock.Mock(pinned=pinned, is_system=mock.Mock(return_value=system),
                             delete=mock.AsyncMock())

        messages = [message(), message(pinned=True), message(system=True)]
        deleted = []

        async def purge(limit, check):
            deleted.extend(m for m in messages if check(m))

        async def history(limit):
            for item in messages[1:]:
                yield item

        # The status line was among the deleted messages.
        store.set_thread("1", "status_message_id", "99")
        status = mock.Mock(edit=mock.AsyncMock(
            side_effect=discord.NotFound(mock.Mock(status=404, reason="Not Found"), "gone")))
        thread = mock.Mock(id=1, purge=purge, history=history, send=mock.AsyncMock(),
                           get_partial_message=mock.Mock(return_value=status))
        client = bot.Switchboard(valve, {1}, set())
        self.assertEqual(await client.reset_thread(thread), "")
        self.assertEqual(deleted, messages[:1])
        messages[2].delete.assert_awaited_once()
        messages[1].delete.assert_not_awaited()
        thread.send.assert_not_awaited()  # nothing is posted back into the emptied thread
        self.assertIsNone(store.thread("1")["status_message_id"])
        self.assertEqual(valve.active("1"), "hermes")
        self.assertEqual((store.open_task("1")["id"], store.thread("1")["repo"]), (task, "demo"))
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)


class SharedMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def test_server_threads_share_tasks_and_a_dm_does_not(self):
        store = Store()
        adapters = {"hermes": Fake("hermes", sandboxed=False), "opencode": Fake("opencode")}
        valve = Valve(store, adapters, FakeSpaces(), files_dir=tempfile.mkdtemp())
        for chat, private in (("1", False), ("2", False), ("dm", True)):
            store.set_private(chat, private)
        for chat in ("1", "2", "dm"):
            await valve.choose_repo(chat, "demo")
            await valve.transfer(chat, "opencode")
            await valve.message(chat, f"work from {chat}")
            await valve.reset_harness(chat)
        first, second, dm = (store.open_task(c)["id"] for c in ("1", "2", "dm"))
        self.assertEqual([t["id"] for t in store.tasks("1")], [first, second])  # own first
        self.assertEqual([t["id"] for t in store.tasks("2")], [second, first])
        self.assertEqual([t["id"] for t in store.tasks("dm")], [dm])
        self.assertIsNone(store.task("1", dm))
        self.assertIsNone(store.task("dm", first))
        # Picking up another thread's task brings it here, with its conversation.
        await valve.resume("1", second)
        self.assertEqual(store.open_task("1")["id"], second)
        self.assertEqual(valve.active("1"), "opencode")
        self.assertIsNotNone(store.session(f"1#{second}", "opencode"))
        self.assertIsNone(store.open_task("2"))


class ConfirmationTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_latest_one_stays(self):
        client = bot.Switchboard(Valve(Store(), {}, FakeSpaces()), {1}, set())
        first, second = (mock.AsyncMock(channel=mock.Mock(id=1)) for _ in range(2))
        await client.confirm(first, "")
        await client.confirm(second, "")
        first.delete_original_response.assert_awaited_once()
        second.delete_original_response.assert_not_awaited()


class BoxTest(unittest.IsolatedAsyncioTestCase):
    async def test_notices_are_boxed_and_agent_answers_are_not(self):
        client = bot.Switchboard(Valve(Store(), {"hermes": Fake("hermes")}, FakeSpaces()), {1}, set())
        channel = mock.AsyncMock()
        await client.post(channel, Reply("switchboard", "Transferred."))
        self.assertEqual(channel.send.await_args.kwargs["embed"].description, "Transferred.")
        await client.post(channel, Reply("hermes", "Hello."))
        self.assertIn("Hello.", channel.send.await_args.args[0])


class ReviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_proposes_notes_and_applies_only_when_told(self):
        data = Path(tempfile.mkdtemp())
        (data / "intent.jsonl").write_text(
            json.dumps({"at": 9e9, "outcome": "declined offer", "to": "codex"}) + "\n")

        async def ask(text):
            self.assertIn("declined offer", text)
            return "REPORT:\n- one offer declined\nNOTES:\n- reviews only when asked"

        review = Review(data, ask)
        report, notes = await review.run()
        self.assertEqual((report, notes), ("- one offer declined", "- reviews only when asked"))
        self.assertFalse(review.notes.exists())
        review.apply(notes)
        self.assertIn("only when asked", review.notes.read_text())


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_harness_speaks_the_same_protocol(self):
        for kind in (OpenCode, Codex, OpenHands):
            adapter, steering, steps = kind(Path(tempfile.mkdtemp())), Steering(), []
            steering.add("labelled", raw="as typed")

            async def execute(command, work, on_line, run_name, stdin=None, **_):
                for event in ({"type": "session", "id": "s1"}, {"type": "progress", "text": "ls"},
                              {"type": "steered", "id": 1}, {"type": "reply", "text": "done"}):
                    await on_line(json.dumps(event))
                return 0, ""

            async def progress(line):
                steps.append(line)

            adapter.execute = execute
            result = await adapter.run(None, "go", Path("."), progress, "n", steering=steering)
            self.assertEqual((result.text, result.session_id, steering.unread()),
                             ("done", "s1", []))
            self.assertEqual(steps, ["ls", "read your new instruction"])

if __name__ == "__main__":
    unittest.main()
