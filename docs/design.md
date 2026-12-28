# Multiharness design: one pipe, one valve

## Principle

One chat. Exactly one harness is open in a thread at a time, and Hermes is the
default. The valve is code: a model may suggest a switch, only you make it.

## Harnesses and roles

| Role | Harness | Command |
|---|---|---|
| Front desk and non-coding | Hermes | default |
| Coding | OpenCode | `/transfer-to-opencode` |
| Reviewing, read-only | Codex | `/transfer-to-codex` |
| Long workflow tasks | OpenHands | `/transfer-to-openhands` |

## Architecture

```mermaid
flowchart LR
    U([You on Discord]):::you <--> V{{"Switchboard<br/>one harness open per thread"}}:::valve
    V <--> H["Hermes<br/>chat and planning"]:::hermes
    V <--> O["OpenCode<br/>code"]:::opencode
    V <--> C["Codex<br/>review"]:::codex
    V <--> OH["OpenHands<br/>long tasks"]:::openhands
    V <--> M[("Long-term<br/>task memory")]:::store
    subgraph machine["DGX Spark"]
        Q[("Qwen<br/>on vLLM")]:::store
    end
    H & O & C & OH --> Q
    classDef you fill:#dbe4ff,stroke:#5865f2,color:#111
    classDef valve fill:#5865f2,stroke:#3c45a5,color:#fff
    classDef hermes fill:#ffe08a,stroke:#b98900,color:#111
    classDef opencode fill:#b7ebc6,stroke:#2b8a3e,color:#111
    classDef codex fill:#ffc2c2,stroke:#c92a2a,color:#111
    classDef openhands fill:#fcc2e4,stroke:#c2255c,color:#111
    classDef store fill:#e9ecef,stroke:#495057,color:#111
```

The valve keeps the open harness, sessions and tasks in SQLite. Hermes runs on
the host. The other three run in containers, each task in its own clone.

## Which harness is open

```mermaid
stateDiagram-v2
    direction LR
    state "OpenCode, Codex or OpenHands" as Specialist
    [*] --> Hermes
    Hermes --> Specialist: you transfer
    Specialist --> Specialist: transfer again
    Specialist --> Hermes: task-complete or reset-harness
```

From one harness you can also transfer straight to another. While another
harness is open, Hermes receives nothing.

## A task from start to finish

```mermaid
sequenceDiagram
    actor U as You
    participant V as Valve
    participant H as Hermes
    participant O as OpenCode

    U->>V: The login page is broken
    V->>H: message
    H-->>V: this is coding work
    V-->>U: Transfer, fresh, delegate, or stay?
    U->>V: Transfer
    V->>H: summarize for this request
    H-->>V: summary
    V->>O: your request, with the summary
    O-->>V: progress and reply
    V-->>U: progress and reply
    loop until you finish
        U->>V: message
        V->>O: message
        O-->>V: progress and reply
        V-->>U: progress and reply
    end
    U->>V: /task-complete
    V->>O: summarize
    O-->>V: summary
    V->>H: task done, branch name, summary
    V-->>U: Back with Hermes
```

## Commands

| Command | Effect |
|---|---|
| `/repo` | Choose or create the project for this thread |
| `/transfer-to-<harness> [fresh]` | Open that harness, with a summary or without |
| `/new-task` | New task and session, same harness |
| `/resume [task]` | Reopen an earlier task with its harness conversation |
| `/task-complete` | Publish the branch, tell Hermes, return |
| `/reset-harness` | Return to Hermes, sending nothing |
| `/reset-dm` | In a DM: every harness starts over; messages stay |
| `/reset-thread` | Start over and delete the thread's messages, pinned ones excepted (asks first); older tasks can still be picked up |
| `/status`, `/stop` | Who is open; cancel what is running |

## Transfer, or delegate

| Mode | When | Who you talk to |
|---|---|---|
| Transfer | You want to work back and forth | The harness |
| Delegate | A clear task to run on your approval | Hermes |

Hermes is a middle manager. It does its own non-coding work, and may pass coding,
review and long tasks on, but does not do them itself. Its sub-agent and code
execution tools are off. If you switch on full access, it also gets a terminal to
look around the machines, and only its instructions keep it from editing code.

## Tasks, sessions and projects

- A task is one clone on one branch, `agent/t-NNN`.
- Harness sessions belong to the task. Picking a task up restores them.
- Hermes keeps one conversation per thread.
- After `/task-complete` the next task takes the project you name, or asks.
- A harness asked for something outside its task says so and offers to check
  with Hermes.

## Changes made outside

```mermaid
flowchart TD
    A[Before a harness works] --> B[Compare your repository with its task folder]
    B -->|new commits| C[Merge them in and say what changed]
    B -->|uncommitted edits| D[Show them, merge nothing]
    B -->|conflict| E[Merge nothing and name the files]
```

Publishing never overwrites a branch that has commits of yours; the work goes to
`agent/t-NNN-2` instead.

## Reading intent

```mermaid
flowchart TD
    A[Your message] --> B["The local model reads it, knowing what is running<br/>and your earlier tasks"]
    B -->|chat or addition| C[Goes to the harness]
    B -->|earlier task or new coding job| D[A button: you confirm]
    B -->|urgent stop| E[The current step is cut short]
```

The label is one of chat, code, review, resume, past, add or interrupt. If the model
can't be asked, the message goes through unchanged. Each reading, and the button
you press, is logged to `intent.jsonl` in the data folder.

## Adding instructions mid-task

A message sent while a harness works changes the answer being produced; it does
not get a reply of its own.

```mermaid
sequenceDiagram
    actor U as You
    participant V as Valve
    participant H as Harness

    U->>V: fix the parser
    V->>H: prompt
    H->>H: running a step
    U->>V: also leave the tests alone
    V-->>U: reaction, and a Stop now button
    alt the harness can take it mid-turn
        V->>H: message, read between steps
    else it cannot
        H-->>V: step finished
        V->>H: start again with your addition and the results so far
    end
    H-->>V: one reply
    V-->>U: one reply
```

| Harness | How it takes a message |
|---|---|
| OpenCode | Mid-turn, through `opencode serve` |
| Codex | Mid-turn, through `codex app-server` |
| OpenHands | Mid-turn, through its Python library |
| Hermes | Restarted once the running step ends |

The bridges are in `switchboard/bridges/` and share one protocol of JSON lines.

An urgent message, or Stop now, cuts the step short.

## Restarts

The open harness, sessions, tasks, waiting messages and unanswered buttons are
in SQLite. A job cut off by a restart is reported in its thread, with anything
not passed on, and is not run again on its own. Containers left behind are
stopped at startup.

## Project tests

Dependencies the project declares are installed into the task folder first, with
network. The tests then run without it.

## Remembering past tasks

```mermaid
flowchart TB
    subgraph write["While you work"]
        direction LR
        A[A task opens]:::valve --> B[Each request<br/>is logged]:::valve --> C["/task-complete<br/>writes a summary"]:::valve
    end
    write --> M[("Task memory in SQLite<br/>project, title, requests,<br/>summary, saved sessions")]:::store
    Q(["Did we work on the parser?"]):::you --> I{{"Local model<br/>reads the intent"}}:::valve
    I --> S["Search records by meaning,<br/>this thread ranked first"]:::valve
    M --> S
    S -->|to carry on| R["A button: resume the task<br/>with its harness session"]:::opencode
    S -->|to ask about it| H["Hermes answers<br/>from the records"]:::hermes
    classDef you fill:#dbe4ff,stroke:#5865f2,color:#111
    classDef valve fill:#5865f2,stroke:#3c45a5,color:#fff
    classDef hermes fill:#ffe08a,stroke:#b98900,color:#111
    classDef opencode fill:#b7ebc6,stroke:#2b8a3e,color:#111
    classDef codex fill:#ffc2c2,stroke:#c92a2a,color:#111
    classDef openhands fill:#fcc2e4,stroke:#c2255c,color:#111
    classDef store fill:#e9ecef,stroke:#495057,color:#111
```

The database keeps each task's title, latest requests, summary and saved
session. All server threads share this memory, the current thread's tasks ranked
first; a DM keeps its own. Nothing is loaded into a conversation until you ask
about past work while Hermes is open.

| What | Lasts | Cleared by |
|---|---|---|
| Task records | Across resets and restarts | Nothing in the chat |
| A task's harness sessions | With the task | `/reset-thread` or `/reset-dm`, for the open task |
| Hermes conversation | Per thread | `/reset-thread`, `/reset-dm` |
| Open harness, waiting messages, buttons | Across restarts | Use, or a reset |
| Routing notes | Until replaced | The next ones you apply |
| `environment.md` | Yours to edit | You |

## Weekly review

```mermaid
flowchart TD
    A[Saturday, or /review] --> B[Read the week: offers, transfers, resets, tests, your button presses]
    B --> C[The model writes a report and proposed routing notes]
    C --> D{You press Apply?}
    D -->|yes| E[Hermes and the intent check use the notes]
    D -->|no| F[Nothing changes]
```

## Evals

`evals/run.py` checks each harness on the real model: it does its job, keeps a
conversation, and adapts to a message sent mid-task. It also scores intent
reading on the cases in `evals/intent_cases.json`.

## Attachments

Files belong to the task and are deleted when it completes. Short documents go
into the message; long ones are searched and read in parts. In chat with Hermes
only the latest files are kept.
