import os
import tempfile
import unittest

from switchboard.adapters import echo_adapters
from switchboard.store import Store
from switchboard.valve import BOT, Valve

T = "thread-1"


class ValveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store()
        self.valve = Valve(self.store, echo_adapters(self.store))

    async def say(self, text):
        return (await self.valve.message(T, text))[0]

    async def test_hermes_is_default(self):
        self.assertEqual((await self.say("hi")).speaker, "hermes")

    async def test_only_open_harness_receives(self):
        await self.say("hi")
        hermes = self.store.session(T, "hermes")
        await self.valve.transfer(T, "opencode")
        self.assertEqual((await self.say("fix it")).speaker, "opencode")
        self.assertEqual(self.store.echo_history(hermes), ["hi"])

    async def test_context_and_fresh(self):
        await self.say("login is broken")
        self.assertIn("login is broken", (await self.valve.transfer(T, "opencode"))[0].text)
        await self.say("secret reasoning")
        notice = (await self.valve.transfer(T, "codex", fresh=True))[0].text
        self.assertNotIn("secret reasoning", notice)

    async def test_returning_resumes_session(self):
        await self.valve.transfer(T, "opencode")
        await self.say("one")
        await self.valve.transfer(T, "codex")
        await self.valve.transfer(T, "opencode")
        self.assertIn("message 2", (await self.say("two")).text)

    async def test_task_complete_returns_and_closes(self):
        await self.valve.transfer(T, "opencode")
        await self.say("one")
        reply = (await self.valve.task_complete(T))[0]
        self.assertEqual((reply.speaker, self.valve.active(T)), (BOT, "hermes"))
        self.assertIsNone(self.store.open_task(T))
        self.assertIsNone(self.store.session(T, "opencode"))

    async def test_reset_keeps_task_and_session(self):
        await self.valve.transfer(T, "opencode")
        session = self.store.session(T, "opencode")
        await self.valve.reset_harness(T)
        self.assertEqual(self.valve.active(T), "hermes")
        self.assertIsNotNone(self.store.open_task(T))
        self.assertEqual(self.store.session(T, "opencode"), session)

    async def test_new_task_stays_in_harness(self):
        await self.valve.transfer(T, "opencode")
        first = self.store.session(T, "opencode")
        await self.valve.new_task(T)
        self.assertEqual(self.valve.active(T), "opencode")
        self.assertNotEqual(self.store.session(T, "opencode"), first)

    async def test_failed_transfer_leaves_pipe_alone(self):
        async def boom(brief):
            raise RuntimeError("down")

        self.valve.adapters["codex"].start = boom
        with self.assertLogs("switchboard.valve"):
            reply = (await self.valve.transfer(T, "codex"))[0]
        self.assertIn("still with Hermes", reply.text)
        self.assertEqual(self.valve.active(T), "hermes")

    async def test_threads_are_independent(self):
        await self.valve.transfer(T, "opencode")
        self.assertEqual(self.valve.active("thread-2"), "hermes")

    async def test_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.db")
            store = Store(path)
            await Valve(store, echo_adapters(store)).transfer(T, "openhands")
            store.db.close()
            store = Store(path)
            self.assertEqual(Valve(store, echo_adapters(store)).active(T), "openhands")
            store.db.close()


if __name__ == "__main__":
    unittest.main()
