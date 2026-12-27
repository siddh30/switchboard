import sys
import types
import unittest

from plugin import Plugin

KEY = "discord:channel:user"


class Ctx:
    def __init__(self):
        self.commands, self.hooks = {}, {}

    def register_command(self, name, handler, **_):
        self.commands[name] = handler

    def register_hook(self, name, callback):
        self.hooks[name] = callback


class PluginTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = Plugin(":memory:")
        self.ctx = Ctx()
        self.plugin.register(self.ctx)

    async def run_command(self, name, args=""):
        return await self.ctx.commands[name](args, session_key=KEY)

    async def say(self, text):
        return await self.ctx.hooks["post_gateway_admission"](session_key=KEY, text=text)

    async def test_hermes_messages_pass_through(self):
        self.assertIsNone(await self.say("hi"))

    async def test_transfer_takes_over_and_carries_context(self):
        await self.say("login is broken")
        self.assertIn("login is broken", await self.run_command("transfer-to-opencode"))
        reply = await self.say("fix it")
        self.assertEqual(reply["action"], "handled")
        self.assertIn("[OpenCode]", reply["reply"])

    async def test_only_last_messages_are_kept(self):
        for text in ("one", "two", "three", "four"):
            await self.say(text)
        self.assertEqual(self.plugin.store.echo_history(KEY), ["two", "three", "four"])

    async def test_report_reaches_hermes_once(self):
        fake = types.ModuleType("gateway.session_context")
        fake.get_session_env = lambda name, default="": KEY
        sys.modules.update({"gateway": types.ModuleType("gateway"),
                            "gateway.session_context": fake})
        self.addCleanup(sys.modules.pop, "gateway", None)
        self.addCleanup(sys.modules.pop, "gateway.session_context", None)

        await self.run_command("transfer-to-codex")
        await self.say("review it")
        await self.run_command("task-complete")
        hook = self.ctx.hooks["pre_llm_call"]
        self.assertIn("review it", hook()["context"])
        self.assertIsNone(hook())

    async def test_failure_never_falls_through_to_hermes(self):
        await self.run_command("transfer-to-opencode")

        async def boom(*_):
            raise RuntimeError("down")

        self.plugin.valve.message = boom
        with self.assertLogs("plugin"):
            reply = await self.say("secret")
        self.assertEqual(reply["action"], "handled")


if __name__ == "__main__":
    unittest.main()
