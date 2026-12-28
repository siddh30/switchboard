# Switchboard

**One chat, several coding agents, one local model. You choose who is listening.**

Switchboard is a Discord bot that hands a conversation between agent harnesses,
like a call transfer. Ask for something, get transferred, work directly with
that agent, then come back with a summary. All harnesses use one model served on
your own machine by vLLM.

```mermaid
flowchart LR
    U([You on Discord]) <--> V{Switchboard<br/>one harness open per thread}
    V <--> H[Hermes<br/>chat and planning]
    V <--> O[OpenCode<br/>code]
    V <--> C[Codex<br/>review]
    V <--> OH[OpenHands<br/>long tasks]
    H & O & C & OH --> Q[(Local Qwen on vLLM)]
```

## A handoff

```mermaid
sequenceDiagram
    actor U as You
    participant S as Switchboard
    participant H as Hermes
    participant O as OpenCode

    U->>S: Fix the failing test
    S->>H: message
    H-->>S: This is coding work
    S-->>U: Transfer, delegate, or stay?
    U->>S: Transfer
    S->>H: summarize
    H-->>S: summary
    S->>O: your request, with the summary
    O-->>S: progress and reply
    S-->>U: progress and reply
    loop until you end it
        U->>S: message, even while it works
        S->>O: message
        O-->>S: progress and reply
        S-->>U: progress and reply
    end
    U->>S: /task-complete
    S->>O: summarize
    O-->>S: summary
    S->>H: summary and branch name
    S-->>U: Back with Hermes
```

## Design decisions

- **Code controls the handoff, not a model.** A model can suggest a transfer.
  Only you carry it out.
- **The front desk does not do the specialists' work.** Hermes runs without
  sub-agent or code-execution tools, and without a terminal unless you switch on
  full access. It passes work on, with your approval.
- **The reviewer cannot edit.** Codex gets the task folder mounted read-only.
- **Your own changes are picked up, never overwritten.** Before a harness works,
  new commits in the project are merged into its folder and uncommitted edits are
  shown to it. A branch with commits of yours is left as it is.
- **Agents never work in your checkout.** Each task has its own clone on its own
  branch, inside a container. You merge.
- **Tests decide, not the agent.** Switchboard runs the project's test command
  after a coding turn and feeds failures back.
- **A failed transfer changes nothing.** The switch happens only once the target
  is reachable and the summary is ready.
- **Sessions belong to tasks.** A new task starts new harness sessions; picking
  one back up restores its own. Hermes keeps one conversation per thread. To
  switch tasks you go through Hermes: a harness asks you to connect back first.
- **Attachments belong to tasks.** Every harness on a task can open its files and
  read long documents in parts. `/task-complete` deletes them. In chat with
  Hermes only the latest files are kept.
- **The model reads intent; you confirm.** No keyword rules. Switching to an
  earlier task or a new harness is always a button.
- **You can add instructions mid-task, to any harness.** The reply adapts, and
  there is still only one. OpenCode, Codex and OpenHands read them between their
  own steps; Hermes is restarted with your addition once the running step ends. An urgent message,
  or the Stop now button, cuts the step short.
- **Small state.** One SQLite file, so the open harness, sessions, waiting
  messages and unanswered buttons survive a restart. A job cut off by a restart
  is reported to you and never re-run on its own.

With `SWITCHBOARD_SSH=1`, OpenCode may also edit files outside its project over
SSH when you ask. Those changes are live: there is no branch to review.

## Commands

| Command | Effect |
|---|---|
| `/repo name:<project> [new:True]` | Choose or create the project for this thread |
| `/transfer-to-opencode`, `-codex`, `-openhands` | Open that harness with a summary (`fresh:True` for none) |
| `/reset-session` | Forget the open harness's conversation; files stay |
| `/reset-thread` | Start over and delete the thread's messages, pinned ones excepted (asks first); older tasks can still be picked up |
| `/task-complete` | Publish the branch, tell Hermes, return |
| `/resume [task:N]` | Pick a task back up with its harness conversation; no number lists tasks |
| `/reset-harness` | Return to Hermes, sending nothing |
| `/new-task` | New branch and session in the same harness |
| `/status`, `/stop` | Show who is open; cancel the running turn |
| `/review` | Review the last week now; also sent to you on Saturdays |

When Hermes thinks work belongs elsewhere it offers buttons: transfer, transfer
fresh, delegate (it runs and you stay with Hermes), or stay. @mention the bot to
call it into a thread; after that it answers there without a mention.

## Checking it works

`uv run python -m unittest` tests the routing with stand-ins.
`uv run python -m evals.run` runs each harness against your real model in
throwaway folders. Run it after upgrading a harness, the model or vLLM.

## Setup

Built on an NVIDIA DGX Spark. You need Linux with Docker, `uv`, Hermes, and vLLM
with the Responses API.

    git clone https://github.com/siddh30/switchboard.git ~/projects/mini/switchboard
    cd ~/projects/mini/switchboard
    docker build -t switchboard-sandbox docker
    deploy/cutover.sh      # take over your Hermes Discord bot
    deploy/rollback.sh     # give it back

To use a separate bot, fill in `.env` from `.env.example` and run
`uv run switchboard`. Without Discord: `uv run python -m switchboard.cli`.

Projects are Git repositories under `SWITCHBOARD_PROJECTS`, each with at least
one commit. Set the model with `SWITCHBOARD_MODEL` and `SWITCHBOARD_MODEL_URL`.

Test commands go in `$SWITCHBOARD_DATA/tests.json`:

    {"my-project": "python3 -m pytest -q"}

Before testing, dependencies declared in `uv.lock`, `requirements.txt`,
`pyproject.toml` or `package.json` are installed into the task folder, with
network. The tests then run without network. To install another way, use
`{"my-project": {"setup": "make deps", "test": "make test"}}`. System packages
belong in `docker/Dockerfile`.

Facts every harness should know go in `$SWITCHBOARD_DATA/environment.md` (see
[the example](environment.example.md)). It is read when a session starts. Keep
it out of Git and free of secrets.

## Layout

| File | Job |
|---|---|
| `switchboard/valve.py` | Routing, transfers, tasks. No Discord code |
| `switchboard/adapters.py` | One adapter per harness |
| `switchboard/sandbox.py`, `workspace.py` | Containers and task branches |
| `switchboard/bot.py`, `cli.py` | Discord and terminal front ends |
| `switchboard/store.py` | SQLite state |

    uv run python -m unittest

## Optional: full access

Off by default. With `SWITCHBOARD_SSH=1`:

- OpenCode, Codex and OpenHands can SSH to the hosts in
  `$SWITCHBOARD_DATA/ssh/config`, using a key kept there just for them.
- Hermes gets terminal and file tools on the host, with your own account.

**This removes the protections above.** The containers stop being a boundary,
the reviewer is no longer strictly read-only, and Hermes is kept from doing
other harnesses' work by instructions only. Agents can change or permanently
delete whatever those accounts can. To revoke, set it to `0`, and delete the
key's line from each host's `authorized_keys`.

## Status and limits

The four harnesses have been run end to end from the terminal on a DGX Spark.
The Discord front end is newer and less exercised.

- No evaluation suite yet, so the roles above are choices, not measured results.
- Containers use host networking, because the model server listens on
  localhost. A harness can reach other services on that machine.
- Attachments are ignored.
- The scheduled review of past tasks in the [design](docs/design.md) is not
  built. See also the [build phases](docs/build-phases.md).

Built with Claude Code.

## License

MIT
