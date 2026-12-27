# Switchboard

One chat, several agent harnesses, **one open at a time**. Hermes is the default.
When you transfer, your messages go to that harness and Hermes hears nothing
until you come back. Switching is plain code, not a model's decision.

| Harness | Role | Where it runs |
|---|---|---|
| Hermes | Chat and non-coding work; suggests transfers | Host, without terminal, file, code or sub-agent tools |
| OpenCode | Coding | Container |
| Codex | Review | Container, project mounted read-only |
| OpenHands | Long tasks | Container |

All of them use one local model served by vLLM. See the
[design](docs/design.md) and [build phases](docs/build-phases.md).

## Commands

| Command | Effect |
|---|---|
| `/repo name:<project> [new:True]` | Choose or create the project for this thread |
| `/transfer-to-opencode`, `-codex`, `-openhands` | Open that harness with a summary (`fresh:True` for none) |
| `/task-complete` | Publish the branch, tell Hermes, return |
| `/reset-harness` | Return to Hermes, sending nothing |
| `/reset-session` | Forget the open harness's conversation; files stay |
| `/new-task` | New branch and session in the same harness |
| `/status`, `/stop` | Show who is open; cancel the running turn |

When Hermes thinks work belongs elsewhere it offers buttons: transfer, transfer
fresh, delegate (it runs and you stay with Hermes), or stay. @mention the bot to
call it into a thread; after that it answers there without a mention.

## How work is isolated

Projects are Git repositories under `SWITCHBOARD_PROJECTS`, each with at least
one commit. A task works in its own clone on branch `agent/t-NNN`. On
`/task-complete` that branch is copied into your repository; merging is yours.

Containers see only the task folder and their own state. They **do** use host
networking, because the model server listens on localhost, so a harness can
reach other services on that machine.

Tests to run after each coding turn go in `$SWITCHBOARD_DATA/tests.json`:

    {"my-project": "python3 -m pytest -q"}

They run without network, using what is in `docker/Dockerfile`.

## Your environment

Put facts every harness should know in `$SWITCHBOARD_DATA/environment.md`
(see `environment.example.md`). It is read when a session starts, so after
editing it use `/reset-session`. Keep it out of Git and free of secrets.

## Setup

Needs Docker, `uv`, Hermes, and vLLM with the Responses API.

    docker build -t switchboard-sandbox docker
    deploy/cutover.sh      # take over your Hermes Discord bot
    deploy/rollback.sh     # give it back

To use a separate bot, fill in `.env` from `.env.example` and run
`uv run switchboard`. Without Discord: `uv run python -m switchboard.cli`.

## Limits

Attachments are ignored. There is no scheduled review of past tasks and no
evaluation suite yet.

## Tests

    uv run python -m unittest

## License

MIT
