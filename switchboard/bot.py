"""Discord front end. All routing decisions live in valve.py."""

import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

from . import sandbox
from .config import build_valve
from .review import Review
from .valve import BOT, DEFAULT, Reply

log = logging.getLogger(__name__)
INCOMING = Path(tempfile.gettempdir()) / f"switchboard-incoming-{os.getuid()}"
NO_PINGS = discord.AllowedMentions.none()
HARNESSES = {"opencode": "OpenCode", "codex": "Codex", "openhands": "OpenHands"}
# Discord's own avatar in a colour per harness, so you can tell who is answering.
AVATARS = {name: f"https://cdn.discordapp.com/embed/avatars/{number}.png"
           for name, number in {"hermes": 3, "opencode": 2,  # yellow, green
                                "codex": 4, "openhands": 5}.items()}  # red, pink


def ids(value):
    return {int(v) for v in value.split(",") if v.strip()}


def chunks(text, size=1900):
    return [text[i:i + size] for i in range(0, len(text), size)] or ["(empty reply)"]


def box(text):
    """Switchboard's own words go in a box; the agents' answers are plain messages."""
    return discord.Embed(description=text[:4096], colour=discord.Colour.blurple())


async def boxed(channel, text, **kwargs):
    try:
        return await channel.send(embed=box(text), **kwargs)
    except discord.Forbidden:  # without Embed Links, say it plainly
        return await channel.send(text[:2000], **kwargs)


class Progress:
    """One message, edited at most every 2 seconds, showing the latest steps."""

    def __init__(self, channel, title):
        self.channel, self.title = channel, title
        self.lines, self.message, self.edited, self.started = [], None, 0.0, time.monotonic()

    def text(self, state="⏳"):
        seconds = int(time.monotonic() - self.started)
        head = f"{state} {self.title} · {seconds // 60}m {seconds % 60:02d}s"
        steps = "\n".join(f"• {line[:150]}" for line in self.lines[-5:])
        return f"{head}\n{steps}".replace("```", "'''")

    async def __call__(self, line):
        self.lines.append(" ".join(line.split()))
        if time.monotonic() - self.edited >= 2:
            await self.push()

    async def push(self, state="⏳"):
        self.edited = time.monotonic()
        try:
            if self.message:
                await self.message.edit(embed=box(self.text(state)))
            else:
                self.message = await boxed(self.channel, self.text(state))
        except discord.HTTPException:
            log.warning("could not update progress")

    async def heartbeat(self):
        while True:
            await asyncio.sleep(20)
            await self.push()


class Offer(discord.ui.View):
    """Hermes suggested another harness. Only you turn the valve."""

    def __init__(self, bot, harness, task_text):
        super().__init__(timeout=None)
        self.bot, self.harness, self.task_text = bot, harness, task_text
        label = HARNESSES[harness]
        for text, style, action in (
            (f"Transfer to {label}", discord.ButtonStyle.primary, "context"),
            ("Transfer fresh", discord.ButtonStyle.secondary, "fresh"),
            (f"Delegate to {label}", discord.ButtonStyle.secondary, "delegate"),
            ("Stay", discord.ButtonStyle.secondary, "stay"),
        ):
            button = discord.ui.Button(label=text, style=style, custom_id=f"sb:offer:{action}")
            button.callback = self.choose(action)
            self.add_item(button)

    def choose(self, action):
        async def callback(interaction):
            if interaction.user.id not in self.bot.allowed_users:
                await interaction.response.send_message("Not allowed.", ephemeral=True)
                return
            self.stop()
            self.bot.answered(interaction)
            await interaction.response.edit_message(view=None)
            valve, key = self.bot.valve, str(interaction.channel.id)
            if action == "delegate":
                await self.bot.perform(interaction.channel, f"{HARNESSES[self.harness]} working",
                                       lambda p: valve.delegate(key, self.harness, self.task_text, p))
            elif action == "stay":
                valve.log(thread=key, outcome="declined offer", to=self.harness,
                          text=self.task_text)
            else:
                await self.bot.perform(
                    interaction.channel, "Transferring",
                    lambda p: valve.transfer(key, self.harness, action == "fresh",
                                             self.task_text, p))

        return callback


class RouteBack(discord.ui.View):
    """A harness doesn't recognise the request. Only you decide to go back to Hermes."""

    def __init__(self, bot, wanted):
        super().__init__(timeout=None)
        self.bot, self.wanted = bot, wanted
        for text, style, go in (("Yes, check with Hermes", discord.ButtonStyle.primary, True),
                                ("No, stay here", discord.ButtonStyle.secondary, False)):
            button = discord.ui.Button(label=text, style=style, custom_id=f"sb:back:{int(go)}")
            button.callback = self.choose(go)
            self.add_item(button)

    def choose(self, go):
        async def callback(interaction):
            if interaction.user.id not in self.bot.allowed_users:
                await interaction.response.send_message("Not allowed.", ephemeral=True)
                return
            self.stop()
            self.bot.answered(interaction)
            await interaction.response.edit_message(view=None)
            valve, key = self.bot.valve, str(interaction.channel.id)
            if go:
                await self.bot.perform(interaction.channel, "Checking with Hermes",
                                       lambda p: valve.route_back(key, self.wanted, p))
            else:
                valve.forget_question(key)

        return callback


class PickTask(discord.ui.View):
    """It sounded like an earlier task. Only you switch."""

    def __init__(self, bot, tasks, original):
        super().__init__(timeout=None)
        self.bot, self.original = bot, original
        for number, title in tasks:
            button = discord.ui.Button(label=title, style=discord.ButtonStyle.primary,
                                       custom_id=f"sb:pick:{number}")
            button.callback = self.choose(number)
            self.add_item(button)
        button = discord.ui.Button(label="Just send my message",
                                   style=discord.ButtonStyle.secondary, custom_id="sb:pick:none")
        button.callback = self.choose(None)
        self.add_item(button)

    def choose(self, number):
        async def callback(interaction):
            if interaction.user.id not in self.bot.allowed_users:
                await interaction.response.send_message("Not allowed.", ephemeral=True)
                return
            self.stop()
            self.bot.answered(interaction)
            await interaction.response.edit_message(view=None)
            valve, key = self.bot.valve, str(interaction.channel.id)
            valve.log(thread=key, text=self.original,
                      outcome=f"picked t-{number:03d}" if number else "just send")
            if number:
                await self.bot.perform(interaction.channel, "Resuming",
                                       lambda p: valve.resume(key, number))
            else:
                await self.bot.perform(
                    interaction.channel, f"{valve.label(valve.active(key))} working",
                    lambda p: valve.message(key, self.original, p, read=False))

        return callback


class StopNow(discord.ui.View):
    """Your message waits for the current step. This cuts the step short."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Stop now", style=discord.ButtonStyle.danger, custom_id="sb:stop")
    async def now(self, interaction, _):
        if interaction.user.id not in self.bot.allowed_users:
            await interaction.response.send_message("Not allowed.", ephemeral=True)
            return
        self.stop()
        reply = self.bot.valve.hurry(str(interaction.channel.id))[0]
        await interaction.response.edit_message(content=None, embed=box(reply.text), view=None)


class Approve(discord.ui.View):
    """The review proposes routing notes. They apply only if you say so."""

    def __init__(self, bot, notes):
        super().__init__(timeout=None)
        self.bot, self.notes = bot, notes
        for text, style, apply in (("Apply notes", discord.ButtonStyle.primary, True),
                                   ("Skip", discord.ButtonStyle.secondary, False)):
            button = discord.ui.Button(label=text, style=style,
                                       custom_id=f"sb:review:{int(apply)}")
            button.callback = self.choose(apply)
            self.add_item(button)

    def choose(self, apply):
        async def callback(interaction):
            if interaction.user.id not in self.bot.allowed_users:
                await interaction.response.send_message("Not allowed.", ephemeral=True)
                return
            self.stop()
            self.bot.answered(interaction)
            if apply:
                self.bot.review.apply(self.notes)
            await interaction.response.edit_message(view=None)
            await interaction.followup.send(embed=box("Routing notes updated." if apply else "Skipped."))

        return callback


class ConfirmReset(discord.ui.View):
    """Deleted messages can't be brought back, so ask first."""

    def __init__(self, bot):
        super().__init__(timeout=60)
        self.bot = bot

    @discord.ui.button(label="Reset and delete messages", style=discord.ButtonStyle.danger)
    async def reset(self, interaction, _):
        if interaction.user.id not in self.bot.allowed_users:
            await interaction.response.send_message("Not allowed.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content=None, embed=box("Resetting..."), view=None)
        problem = await self.bot.reset_thread(interaction.channel)
        await self.bot.confirm(interaction, problem)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, _):
        self.stop()
        await interaction.response.edit_message(content=None, embed=box("Nothing was changed."), view=None)


class Switchboard(discord.Client):
    def __init__(self, valve, users, channels, review=None):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=NO_PINGS)
        self.valve, self.allowed_users, self.allowed_channels = valve, users, channels
        self.tree = app_commands.CommandTree(self)
        self.review = review
        self.notices = []
        self.clearing = set()  # threads being reset
        self.confirmed = {}  # thread id -> the last reset's confirmation
        self._register()

    def listening(self, channel):
        """Answer unprompted only in DMs, listed channels, and where you've called it."""
        if isinstance(channel, discord.DMChannel) or self.valve.store.joined(str(channel.id)):
            return True
        parent = getattr(channel, "parent_id", None)
        return channel.id in self.allowed_channels or parent in self.allowed_channels

    def view(self, kind, data):
        kinds = {"offer": Offer, "back": RouteBack, "pick": PickTask, "review": Approve}
        return kinds[kind](self, *data)

    async def ask(self, channel, text, kind, *data):
        """Post buttons and remember them, so they still work after a restart."""
        message = await boxed(channel, text, view=self.view(kind, data))
        self.valve.store.keep_buttons(message.id, kind, data)

    def answered(self, interaction):
        self.valve.store.drop_buttons(interaction.message.id)

    async def setup_hook(self):
        for message_id, kind, data in self.valve.store.buttons():
            self.add_view(self.view(kind, data), message_id=message_id)
        self.add_view(StopNow(self))
        stopped = await sandbox.sweep()
        if stopped:
            log.info("stopped %d containers left from before", stopped)
        self.notices = self.valve.recover()
        # Global commands, so they also work in DMs. This replaces the app's earlier set.
        await self.tree.sync()
        if self.review:
            self.saturday.start()

    @tasks.loop(hours=1)
    async def saturday(self):
        """From 10:00 on Saturday, once, to you in a DM."""
        now = time.localtime()
        if now.tm_wday != 5 or now.tm_hour < 10 or self.review.done_today():
            return
        try:
            for user_id in self.allowed_users:
                user = await self.fetch_user(user_id)
                await self.send_review(await user.create_dm())
                break  # one review, to one person
        except Exception:
            log.exception("weekly review failed")

    @saturday.before_loop
    async def before_saturday(self):
        await self.wait_until_ready()

    async def send_review(self, channel):
        report, notes = await self.review.run()
        for chunk in chunks(f"**Weekly review**\n{report}"):
            await boxed(channel, chunk)
        if notes:
            for chunk in chunks(f"Proposed routing notes:\n{notes}"):
                await boxed(channel, chunk)
            await self.ask(channel, "Use these?", "review", notes)

    async def on_ready(self):
        log.info("connected as %s", self.user)
        await self.sort_chats()
        notices, self.notices = self.notices, []  # on_ready also fires on reconnects
        for thread_id, text in notices:
            try:
                await self.post(await self.fetch_channel(int(thread_id)), Reply(BOT, text))
            except discord.HTTPException:
                log.warning("could not say what was interrupted")

    def remember(self, channel):
        """Note the chat, and whether it is a DM: DM tasks are not shared."""
        key = str(channel.id)
        self.valve.store.join(key)
        self.valve.store.set_private(key, isinstance(channel, discord.DMChannel))

    async def sort_chats(self):
        """Older records don't say which chats are DMs. Ask Discord once."""
        for key in self.valve.store.unsorted():
            if not key.isdigit():
                continue
            try:
                self.remember(await self.fetch_channel(int(key)))
            except discord.HTTPException:
                log.info("could not look up an old chat; it stays on its own")

    async def post(self, channel, reply):
        """Post under the harness's name via a webhook, else prefix the name."""
        label = self.valve.label(reply.speaker)
        webhook, extra = None, {}
        if reply.speaker != BOT:
            parent = channel.parent if isinstance(channel, discord.Thread) else channel
            if isinstance(parent, discord.TextChannel):
                try:
                    hooks = await parent.webhooks()
                    webhook = next((h for h in hooks if h.user == self.user), None)
                    webhook = webhook or await parent.create_webhook(name="switchboard")
                except discord.HTTPException:
                    webhook = None
            if isinstance(channel, discord.Thread):
                extra["thread"] = channel
        for chunk in chunks(reply.text):
            if webhook:
                picture = AVATARS.get(reply.speaker)
                await webhook.send(chunk, username=label, allowed_mentions=NO_PINGS, **extra,
                                   **({"avatar_url": picture} if picture else {}))
            elif reply.speaker == BOT:
                await boxed(channel, chunk)
            else:
                await channel.send(f"**{label}**  {chunk}")
        if reply.suggestion and reply.suggestion[0] in HARNESSES:
            harness, task_text = reply.suggestion
            await self.ask(channel, f"Hand this to {HARNESSES[harness]}? *{task_text[:300]}*",
                           "offer", harness, task_text)
        if reply.tasks:
            await self.ask(channel, "Choose one:", "pick", reply.tasks, reply.original)
        if reply.route_back:
            await self.ask(channel, "Route back to Hermes?", "back", reply.route_back)

    async def reset_thread(self, thread):
        """Forget the conversations, then delete the messages, many at a time.

        Returns what went wrong, or nothing."""
        key = str(thread.id)
        if key in self.clearing:
            return "Already resetting this thread. Let it finish."
        if self.valve.busy(key):
            return "Still working on your last request. /stop it first. Nothing was changed."
        self.clearing.add(key)
        try:
            await self.valve.reset_thread(key)
            await thread.purge(limit=None, check=lambda m: not m.pinned and not m.is_system())
            # Discord's own notices can't go in bulk, and some can't be deleted at all.
            async for message in thread.history(limit=None):
                if message.is_system() and not message.pinned:
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass
            problem = ""
        except discord.Forbidden:
            problem = ("I need Manage Messages and Read Message History to delete the messages. "
                       "Some may be left.")
        except discord.HTTPException as error:
            problem = f"Some messages could not be deleted: {error}"
        finally:
            self.clearing.discard(key)
        await self.refresh_status(thread)
        return problem

    async def confirm(self, interaction, problem):
        """Say how the reset went. Only the latest confirmation is left on screen."""
        previous = self.confirmed.pop(interaction.channel.id, None)
        self.confirmed[interaction.channel.id] = interaction
        try:  # Discord stops allowing changes to a confirmation after 15 minutes
            await interaction.edit_original_response(content=None, embed=box(problem or (
                "🧹 Fresh start: every harness begins a new conversation. Project, tasks, files "
                "and branches are unchanged.")))
            if previous:
                await previous.delete_original_response()
        except discord.HTTPException:
            log.info("could not update a reset confirmation")

    def status_line(self, key):
        """Only who is open. /status gives the project and task when you ask."""
        return f"Active: {self.valve.label(self.valve.active(key))}"

    async def refresh_status(self, channel):
        """Update a status line that survived a clear. Never post a new one."""
        key = str(channel.id)
        message_id = self.valve.store.thread(key)["status_message_id"]
        if not message_id:
            return
        try:
            await channel.get_partial_message(int(message_id)).edit(content=None,
                                                                   embed=box(self.status_line(key)))
        except discord.NotFound:
            self.valve.store.set_thread(key, "status_message_id", None)
        except discord.HTTPException:
            log.info("could not update the status message")

    async def update_status(self, channel):
        """Keep one pinned message saying who is open. Skipped without permission."""
        key = str(channel.id)
        text, message_id = self.status_line(key), self.valve.store.thread(key)["status_message_id"]
        try:
            if message_id:
                try:
                    await channel.get_partial_message(int(message_id)).edit(content=None, embed=box(text))
                    return
                except discord.NotFound:
                    pass
            message = await boxed(channel, text)
            self.valve.store.set_thread(key, "status_message_id", str(message.id))
            await message.pin()
        except discord.HTTPException:
            log.info("could not pin or update the status message")

    async def perform(self, channel, title, action):
        """Run a valve action with live progress, then post what it returns."""
        if self.valve.busy(str(channel.id)):
            await self.post(channel, Reply(BOT, "⏳ Still working on your last request. /stop"
                                                " to cancel it."))
            return
        progress = Progress(channel, title)
        heartbeat = asyncio.create_task(progress.heartbeat())
        try:
            async with channel.typing():
                replies = await action(progress)
        finally:
            heartbeat.cancel()
        if progress.message:
            await progress.push("✔️")
        before = self.valve.store.thread(str(channel.id))["status_message_id"]
        for reply in replies:
            await self.post(channel, reply)
        key = str(channel.id)
        if before or self.valve.active(key) != DEFAULT:
            await self.update_status(channel)
        for reply in replies:
            if reply.then:
                await self.perform(channel, f"{self.valve.label(self.valve.active(key))} working",
                                   lambda p, text=reply.then:
                                   self.valve.message(key, text, p, read=False))

    async def on_message(self, message):
        if message.author.bot or message.webhook_id:
            return
        if not message.content and not message.attachments:
            return
        if message.author.id not in self.allowed_users:
            return
        called = self.user in message.mentions
        if not called and not self.listening(message.channel):
            return
        key = str(message.channel.id)
        self.remember(message.channel)
        text = message.content
        for mention in (f"<@{self.user.id}>", f"<@!{self.user.id}>"):
            text = text.replace(mention, "")
        text = text.strip()
        if not text and not message.attachments:
            await self.post(message.channel, Reply(BOT, self.valve.status(key)))
            return
        text = text or "Look at what I attached."
        files = []
        if message.attachments:
            try:
                files = await self.download(message)
            except (discord.HTTPException, OSError) as error:
                await self.post(message.channel, Reply(BOT, f"⚠️ Couldn't read that file: {error}"))
                return
        replies = await self.valve.interject(key, text, files)
        if replies is not None:
            for reply in replies:
                if reply.ack:  # no message of its own; the answer will reflect it
                    try:
                        await message.add_reaction("🛑" if reply.urgent else "👀")
                        if reply.stop_button:
                            await boxed(message.channel, "Applies after this step.",
                                        view=StopNow(self), delete_after=600)
                        continue
                    except discord.HTTPException:
                        pass
                await self.post(message.channel, reply)
        else:
            title = f"{self.valve.label(self.valve.active(key))} working"
            await self.perform(message.channel, title,
                               lambda p: self.valve.message(key, text, p, files))
        if files:
            shutil.rmtree(files[0].parent, ignore_errors=True)

    async def download(self, message):
        """This message's files, in a throwaway folder of their own."""
        folder = Path(tempfile.mkdtemp(dir=INCOMING))
        files = []
        for number, item in enumerate(message.attachments, 1):
            name = re.sub(r"[^A-Za-z0-9._-]", "_", item.filename)[-60:]
            files.append(folder / f"{message.id % 1_000_000}-{number}-{name}")
            await item.save(files[-1])
        if not files:
            shutil.rmtree(folder, ignore_errors=True)
        return files

    async def command(self, interaction, title, action):
        if interaction.user.id not in self.allowed_users:
            await interaction.response.send_message("Not allowed.", ephemeral=True)
            return
        key = str(interaction.channel.id)
        self.remember(interaction.channel)
        await interaction.response.send_message(embed=box(f"`/{interaction.command.name}`"))
        await self.perform(interaction.channel, title, lambda p: action(key, p))

    def _add(self, name, description, callback):
        self.tree.add_command(app_commands.Command(
            name=name, description=description, callback=callback))

    def _register(self):
        valve = self.valve
        for name, label in HARNESSES.items():
            self._add_transfer(name, label)

        async def task_complete(interaction: discord.Interaction):
            await self.command(interaction, "Completing task",
                               lambda key, p: valve.task_complete(key, p))

        async def reset_harness(interaction: discord.Interaction):
            await self.command(interaction, "Resetting", lambda key, p: valve.reset_harness(key))

        async def reset_dm(interaction: discord.Interaction):
            if not isinstance(interaction.channel, discord.DMChannel):
                await interaction.response.send_message(
                    "/reset-dm only works in a DM. Here, use /reset-thread.", ephemeral=True)
                return
            await self.command(interaction, "Resetting", lambda key, p: valve.reset_thread(key))

        async def reset_thread(interaction: discord.Interaction):
            if interaction.user.id not in self.allowed_users:
                await interaction.response.send_message("Not allowed.", ephemeral=True)
                return
            if not isinstance(interaction.channel, discord.Thread):
                await interaction.response.send_message(
                    "/reset-thread only works inside a server thread. In a DM, use /reset-dm.",
                    ephemeral=True)
                return
            await interaction.response.send_message(
                "Every harness starts over, and the messages in this thread are permanently "
                "deleted (pinned ones stay).", view=ConfirmReset(self), ephemeral=True)

        async def new_task(interaction: discord.Interaction):
            await self.command(interaction, "New task", lambda key, p: valve.new_task(key))

        async def resume(interaction: discord.Interaction, task: int = 0):
            await self.command(interaction, "Resuming",
                               lambda key, p: valve.resume(key, task or None))

        async def repo(interaction: discord.Interaction, name: str = "", new: bool = False):
            await self.command(interaction, "Project",
                               lambda key, p: valve.choose_repo(key, name or None, new))

        async def review(interaction: discord.Interaction):
            if interaction.user.id not in self.allowed_users or not self.review:
                return
            await interaction.response.send_message(embed=box("Reviewing the last week..."))
            await self.send_review(interaction.channel)

        async def status(interaction: discord.Interaction):
            if interaction.user.id in self.allowed_users:
                await interaction.response.send_message(embed=box(valve.status(str(interaction.channel.id))))

        async def stop(interaction: discord.Interaction):
            if interaction.user.id in self.allowed_users:
                reply = valve.stop(str(interaction.channel.id))[0]
                await interaction.response.send_message(embed=box(reply.text))

        self._add("task-complete", "Publish the branch and return to Hermes", task_complete)
        self._add("reset-harness", "Return to Hermes without a summary", reset_harness)
        self._add("reset-dm", "Start every harness over in this DM; messages stay", reset_dm)
        self._add("reset-thread", "Start every harness over and delete this thread's messages", reset_thread)
        self._add("new-task", "Start a new task in this harness", new_task)
        self._add("resume", "Pick an earlier task back up (no number lists them)", resume)
        self._add("repo", "Choose or create the project for this thread", repo)
        self._add("review", "Review the last week and propose routing notes", review)
        self._add("status", "Show which harness is open", status)
        self._add("stop", "Cancel what is running here", stop)

    def _add_transfer(self, name, label):
        async def callback(interaction: discord.Interaction, fresh: bool = False):
            await self.command(
                interaction, "Transferring",
                lambda key, p: self.valve.transfer(key, name, fresh, None, p))

        self._add(f"transfer-to-{name}", f"Open {label}", callback)


def main():
    logging.basicConfig(level=logging.INFO)
    shutil.rmtree(INCOMING, ignore_errors=True)  # nothing survives a restart
    INCOMING.mkdir(mode=0o700)
    valve = build_valve()
    token = os.getenv("DISCORD_TOKEN")
    users = ids(os.getenv("ALLOWED_USER_IDS", ""))
    if not token or not users:
        raise SystemExit("Set DISCORD_TOKEN and ALLOWED_USER_IDS in .env")
    review = Review(Path(os.getenv("SWITCHBOARD_DATA",
                                   "~/.local/share/switchboard")).expanduser())
    Switchboard(valve, users, ids(os.getenv("ALLOWED_CHANNEL_IDS", "")), review).run(
        token, log_handler=None)


if __name__ == "__main__":
    main()
