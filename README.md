# Switchboard

One chat, several agent harnesses, **one open at a time**. Hermes is the default.
When you transfer, your messages go to that harness and Hermes hears nothing
until you come back. The switching is plain code, not a model's decision.

## Status

Step 1 of the [build phases](docs/build-phases.md): the valve, with **echo
harnesses**. They repeat what you send and call no model. Real adapters for
Hermes, OpenCode, Codex and OpenHands are not built yet, and neither are
Hermes's transfer suggestions. See the [design](docs/design.md) for the plan.

## Commands

| Command | Effect |
|---|---|
| `/transfer-to-opencode`, `-codex`, `-openhands` | Open that harness with a summary |
| the same with `fresh: True` | New session, no context |
| `/task-complete` | Save a summary and return to Hermes |
| `/reset-harness` | Return to Hermes, sending nothing |
| `/new-task` | New task in the same harness |
| `/status` | Show which harness is open |

## Use it inside an existing Hermes bot

    ln -s "$PWD/plugin" ~/.hermes/plugins/switchboard
    hermes plugins enable switchboard
    hermes gateway restart

No new bot or token is needed. In this mode Hermes is the real Hermes and the
other harnesses are echoes. Transfer fresh with `/transfer-to-codex fresh`, and
use `/harness` to see who is open. Attachments are not forwarded yet.

To remove it: `hermes plugins disable switchboard`, then restart the gateway.

## Run as a separate bot instead


1. In the Discord Developer Portal, create an application and bot. Turn on
   **Message Content Intent**.
2. Invite it with the `bot` and `applications.commands` scopes and these
   permissions: View Channels, Send Messages, Send Messages in Threads, Read
   Message History, Manage Webhooks, Manage Messages, Pin Messages.
3. Copy `.env.example` to `.env` and fill it in. Never commit it.
4. Run `uv run switchboard`.

Run one copy at a time. In DMs, replies are prefixed with the harness name
because Discord has no webhooks there.

## Tests

    python3 -m unittest

## License

MIT
