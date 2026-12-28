# Multiharness design: one pipe, one valve

## Principle

One chat. Exactly one harness is open in a thread at a time. Hermes is the
default. The valve is code: a model may suggest a transfer, only you turn it.

## Harnesses and roles

| Role | Harness | Command |
|---|---|---|
| Front desk and non-coding | Hermes | default |
| Coding | OpenCode | `/transfer-to-opencode` |
| Reviewing, read-only | Codex | `/transfer-to-codex` |
| Long workflow tasks | OpenHands | `/transfer-to-openhands` |

## Hermes is a middle manager

Hermes does its own non-coding work. Coding, review and long tasks belong to
other harnesses: Hermes may pass them on, but never does them itself, even if
you decline.

| Mode | When | Who you talk to |
|---|---|---|
| Transfer | You want to work back and forth | The harness |
| Delegate | A clear task you want done in the background | Hermes |

Rules for delegation:
- Hermes proposes the harness and the brief; you approve with one tap.
- It goes through the valve, like a transfer. Hermes's built-in sub-agents stay
  off, because they would do the work as Hermes.
- Hermes reports the harness's result and names the harness. It does not fix
  or finish the work itself.
- If the harness has a question, Switchboard offers to transfer you to it.
- One writer per task branch.

Enforce "never does it itself" with settings: the Hermes profile behind
Switchboard has sub-agents, code execution, file editing and terminal tools
turned off. Its only route to other harnesses is the valve.

## Architecture

```mermaid
flowchart TD
    U([You in Discord]) <--> V{Valve: one harness open per thread}
    V <-->|default| H[Hermes: chat and non-coding]
    V <-->|transfer| O[OpenCode: coding]
    V <-->|transfer| C[Codex: review, read-only]
    V <-->|transfer| OH[OpenHands: long tasks]
    V --- DB[(SQLite: active harness, sessions, tasks)]
    O --> W[Task branch and worktree]
    C -.->|reads| W
    OH --> W
    H --> Q[(Qwen on DGX Spark)]
    O --> Q
    C --> Q
    OH --> Q
```

## Which harness is open

```mermaid
stateDiagram-v2
    state "Hermes (default)" as H
    state "OpenCode" as O
    state "Codex" as C
    state "OpenHands" as OH

    [*] --> H
    H --> O: transfer
    H --> C: transfer
    H --> OH: transfer
    O --> C: transfer
    C --> O: transfer
    O --> OH: transfer
    OH --> O: transfer
    C --> OH: transfer
    OH --> C: transfer
    O --> H: task-complete or reset-harness
    C --> H: task-complete or reset-harness
    OH --> H: task-complete or reset-harness
```

While you are transferred to another harness, Hermes receives nothing.

## A transfer from start to finish

```mermaid
sequenceDiagram
    actor U as You
    participant V as Valve
    participant H as Hermes
    participant O as OpenCode
    participant C as Codex

    U->>V: The login page is broken
    V->>H: message
    H-->>V: suggest transfer to OpenCode
    V-->>U: Transfer? (with context, fresh, or no)
    U->>V: with context
    V->>H: summarize
    H-->>V: summary
    V->>O: start session with summary
    O-->>V: ready
    V-->>U: Transferred to OpenCode, summary shown

    loop until you transfer or finish
        U->>V: message
        V->>O: message
        O-->>V: progress and replies
        V-->>U: progress and replies
    end

    U->>V: /transfer-to-codex
    V->>O: summarize
    O-->>V: summary
    V->>C: summary and diff
    V-->>U: Transferred to Codex
    U->>V: review it
    V->>C: message
    C-->>V: findings
    V-->>U: findings

    U->>V: /transfer-to-opencode
    V->>C: summarize
    C-->>V: findings summary
    V->>O: resume same session with findings
    V-->>U: Back with OpenCode

    U->>V: /task-complete
    V->>O: summarize
    O-->>V: summary
    V->>H: summary, changed files, session IDs
    V-->>U: Back with Hermes
```

## Commands

| Command | Effect |
|---|---|
| `/transfer-to-<harness>` | Open that harness |
| `/new-task` | New task and session, same harness |
| `/resume [task:N]` | Reopen an earlier task with its harness session |
| `/task-complete` | Save summary, return to Hermes |
| `/reset-harness` | Return to Hermes without a summary; nothing is deleted |

A task ending does not close the pipe. Only you do.

## Transfer with or without context

A transfer needs no prompt. It takes a mode:

| Command | What the new harness gets |
|---|---|
| `/transfer-to-<harness>` | A summary of the conversation, task, branch and changed files |
| `/transfer-to-<harness> fresh` | Repo and branch only, in a new session |

After the switch the harness confirms what it received and waits for you. It
does not start work from the summary alone.

- The current harness writes the summary; the valve adds branch and changed
  files from git.
- The summary is posted in the thread, so you can correct it.
- If summarizing fails, the valve says so and asks whether to go fresh.

## Saturday review

A Hermes scheduled job reads the week's records and proposes changes.

Record per task:
- your first message, and who started the transfer (you or Hermes)
- transfers Hermes suggested that you declined
- resets soon after a transfer (likely a wrong route)
- outcome, tests passed, time taken
- the task summary

It produces:
- a short report
- proposed edits to `routing.md`, the notes Hermes reads when deciding whether
  to suggest a transfer

Rules:
- You approve each edit. Nothing changes by itself.
- Keep `routing.md` short and in git, so a bad edit can be reverted.
- Summarize task by task, then combine, to keep the context small.
- This updates Hermes's notes, not the model.

## Build order

| Step | Build | Passes when |
|---|---|---|
| 1 | Valve with echo harnesses | Transfer, complete and reset work |
| 2 | OpenCode adapter | A follow-up remembers the first message |
| 3 | Hermes adapter and transfer suggestion | A coding request offers a button |
| 4 | Worktrees, tests, progress message | A bug fix arrives on its own branch |
| 5 | Event records | A week of real use is logged |
| 6 | Saturday review | It proposes a rule you agree with |

## Adding instructions mid-task (designed, not built)

Today a message sent while a harness works is queued and runs after the step.
The goal is to have the harness read it between its own tool calls.

At a glance:

```mermaid
flowchart LR
    You -->|message mid-task| A[Alethia]
    A -->|steer| B[Bridge in the task container]
    B <--> H[Harness loop]
    H -->|reads it before its next action| H
    B -->|progress and reply| A
```

In detail:

```mermaid
flowchart LR
    U([You]) -->|message| V[Valve]
    V -->|"prompt / steer / stop<br/>(JSON lines on stdin)"| B
    subgraph C[Task container]
        B[Bridge] <-->|harness's own interface| H[Harness loop]
    end
    B -->|"progress / accepted / reply<br/>(JSON lines on stdout)"| V
```

The valve speaks one small protocol. A bridge per harness translates it, so the
valve never learns four APIs. The bridge lives as long as one turn, inside the
task container, so the sandbox and `/stop` work as they do now.

```mermaid
sequenceDiagram
    participant U as You
    participant V as Valve
    participant B as Bridge
    participant H as Harness
    U->>V: "fix the parser"
    V->>B: prompt
    B->>H: start turn
    H->>H: tool call
    U->>V: "don't touch the tests"
    V->>B: steer
    B->>H: inject
    V-->>U: added to the current step
    H->>H: reads it before the next action
    H-->>B: reply
    B-->>V: reply
    V-->>U: reply
```

| Harness | Interface | Status |
|---|---|---|
| OpenCode 1.19.6 | `opencode serve`, prompt with `delivery: steer` | Tried: a changed instruction was followed mid-run |
| Codex 0.180.0 | `codex app-server`, `turn/steer` | In its protocol schema, not tried |
| Hermes 1.0.7 | `hermes acp`, `/steer` | In its source, not tried |
| OpenHands 1.16.0 | SDK `send_message` on a running conversation | Method exists, mid-run behaviour not tried |

Rules:

- **The queue stays as the fallback.** It takes a message when a harness has no
  bridge, or the turn ends before the message is read.
- **Only the working turn is steered.** Summaries, commits and tests are not.
- **The server stays private.** Containers share the host network, so
  `opencode serve` needs a random port and a password.
- **Files** sent with a steer go to the task's folder; the message names them.

Build order, each step usable on its own:

1. OpenCode bridge. To confirm first: how the end of a turn shows in its event
   stream, and whether existing sessions resume under `serve`.
2. Codex bridge.
3. Hermes. First confirm that `acp` mode keeps the tool restrictions; without
   them Hermes stays on the queue.
4. OpenHands.
