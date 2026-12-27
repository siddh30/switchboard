"""Discord front end. All routing decisions live in valve.py."""

import logging
import os

import discord
from discord import app_commands
from dotenv import load_dotenv

from .adapters import HARNESSES, echo_adapters
from .store import Store
from .valve import BOT, Reply, Valve

log = logging.getLogger(__name__)
NO_PINGS = discord.AllowedMentions.none()


def ids(value):
    return {int(v) for v in value.split(",") if v.strip()}


class Switchboard(discord.Client):
    def __init__(self, valve, users, channels, guild_id=None):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=NO_PINGS)
        self.valve, self.allowed_users, self.allowed_channels = valve, users, channels
        self.guild = discord.Object(id=guild_id) if guild_id else None
        self.tree = app_commands.CommandTree(self)
        self._register()

    def listening(self, channel):
        """Answer unprompted only in DMs, listed channels, and where you've called it."""
        if isinstance(channel, discord.DMChannel) or self.valve.store.joined(str(channel.id)):
            return True
        parent = getattr(channel, "parent_id", None)
        return channel.id in self.allowed_channels or parent in self.allowed_channels

    async def setup_hook(self):
        if self.guild:
            self.tree.copy_global_to(guild=self.guild)
        await self.tree.sync(guild=self.guild)

    async def post(self, channel, reply):
        """Post under the harness's name via a webhook, else prefix the name."""
        label = self.valve.label(reply.speaker)
        chunks = [reply.text[i:i + 1900] for i in range(0, len(reply.text), 1900)] or ["(empty)"]
        webhook, extra = None, {}
        if reply.speaker != BOT:
            parent = channel.parent if isinstance(channel, discord.Thread) else channel
            if isinstance(parent, discord.TextChannel):
                try:
                    hooks = await parent.webhooks()
                    webhook = next((h for h in hooks if h.user == self.user), None)
                    webhook = webhook or await parent.create_webhook(name="switchboard")
                except discord.Forbidden:
                    webhook = None
            if isinstance(channel, discord.Thread):
                extra["thread"] = channel
        for chunk in chunks:
            if webhook:
                await webhook.send(chunk, username=label, allowed_mentions=NO_PINGS, **extra)
            else:
                await channel.send(f"**{label}**  {chunk}")

    async def update_status(self, channel):
        """Keep one pinned message saying who is open. Skipped without permission."""
        key = str(channel.id)
        text = self.valve.status(key)
        message_id = self.valve.store.status_message(key)
        try:
            if message_id:
                await channel.get_partial_message(int(message_id)).edit(content=text)
                return
        except discord.NotFound:
            pass
        except discord.Forbidden:
            return
        try:
            message = await channel.send(text)
            self.valve.store.set_status_message(key, str(message.id))
            await message.pin()
        except discord.Forbidden:
            log.info("no permission to pin the status message")

    async def on_message(self, message):
        if message.author.bot or message.webhook_id or not message.content:
            return
        if message.author.id not in self.allowed_users:
            return
        called = self.user in message.mentions
        if not called and not self.listening(message.channel):
            return
        self.valve.store.join(str(message.channel.id))
        text = message.content
        for mention in (f"<@{self.user.id}>", f"<@!{self.user.id}>"):
            text = text.replace(mention, "")
        text = text.strip()
        if not text:
            await self.post(message.channel, Reply(BOT, self.valve.status(str(message.channel.id))))
            return
        async with message.channel.typing():
            replies = await self.valve.message(str(message.channel.id), text)
        for reply in replies:
            await self.post(message.channel, reply)

    async def run_command(self, interaction, action, switches=True):
        if interaction.user.id not in self.allowed_users:
            await interaction.response.send_message("Not allowed.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        key = str(interaction.channel.id)
        self.valve.store.join(key)
        replies = await action(key)
        await interaction.followup.send("\n".join(r.text for r in replies)[:1900])
        if switches:
            self.valve.store.set_active(key, self.valve.active(key))
            await self.update_status(interaction.channel)

    def _register(self):
        for name, label in HARNESSES.items():
            if name != "hermes":
                self._add_transfer(name, label)

        for command, action, help_text in (
            ("task-complete", self.valve.task_complete, "Save a summary and return to Hermes"),
            ("reset-harness", self.valve.reset_harness, "Return to Hermes without a summary"),
            ("new-task", self.valve.new_task, "New task in the same harness"),
        ):
            self._add_simple(command, action, help_text)

        @self.tree.command(name="status", description="Show which harness is open")
        async def status(interaction: discord.Interaction):
            async def show(key):
                return [Reply(BOT, self.valve.status(key))]
            await self.run_command(interaction, show, switches=False)

    def _add_transfer(self, name, label):
        @app_commands.describe(fresh="Start a new session with no context")
        async def callback(interaction: discord.Interaction, fresh: bool = False):
            await self.run_command(
                interaction, lambda key: self.valve.transfer(key, name, fresh))

        self.tree.add_command(app_commands.Command(
            name=f"transfer-to-{name}", description=f"Open {label}", callback=callback))

    def _add_simple(self, command, action, help_text):
        async def callback(interaction: discord.Interaction):
            await self.run_command(interaction, action)

        self.tree.add_command(app_commands.Command(
            name=command, description=help_text, callback=callback))


def main():
    load_dotenv()
    logging.basicConfig(level=logging.INFO)
    token = os.getenv("DISCORD_TOKEN")
    users = ids(os.getenv("ALLOWED_USER_IDS", ""))
    if not token or not users:
        raise SystemExit("Set DISCORD_TOKEN and ALLOWED_USER_IDS in .env")
    store = Store(os.getenv("SWITCHBOARD_DB", "switchboard.db"))
    guild = os.getenv("DISCORD_GUILD_ID", "").strip()
    Switchboard(
        Valve(store, echo_adapters(store)),
        users,
        ids(os.getenv("ALLOWED_CHANNEL_IDS", "")),
        int(guild) if guild else None,
    ).run(token, log_handler=None)


if __name__ == "__main__":
    main()
