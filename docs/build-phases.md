# Build phases

Design: [design.md](design.md)

## Harnesses and roles

| Role | Harness |
|---|---|
| Front desk: chat, non-coding, suggests transfers | Hermes |
| Coding | OpenCode |
| Reviewing | Codex |
| Long workflow tasks | OpenHands |

## Phase 1: Every harness reachable through the valve

Goal: from one Discord thread, switch to any harness and back. Quality of
the work does not matter yet.

Every harness gets the same adapter:

    start(brief, repo) -> session_id
    send(session_id, message) -> events (progress, reply, error)
    stop(session_id)
    summarize(session_id) -> text

- [ ] Bot with access list (your Discord ID only), SQLite, its own token
- [ ] Echo adapter: transfer, /task-complete, /reset-harness, /status
- [ ] Transfer banner, per-harness name and avatar, pinned status
- [ ] Failed transfer leaves you with Hermes
- [ ] Hermes adapter (default)
- [ ] Hermes profile cannot spawn sub-agents, run code, edit files or use a terminal
- [ ] Hermes can delegate through the valve, after you approve
- [ ] Asked to fix code, Hermes suggests a transfer and changes nothing
- [ ] OpenCode adapter
- [ ] Codex adapter (review, read-only), pointed at the local model
- [ ] OpenHands adapter (long tasks, sandboxed)

Done when: for each harness, a second message remembers the first, the
pipe returns to Hermes, and a bot restart keeps the active harness.

Add one adapter at a time. Before writing each, check that it can run
without a terminal UI and resume a session. If it cannot, note it and
move on.

## Phase 2: Test on a real task

Goal: one small bug with an existing failing test, run end to end.

- [ ] Pick the task and record its starting commit
- [ ] One git worktree and branch per run
- [ ] Time limit and attempt limit
- [ ] Progress message while it works
- [ ] A follow-up question reaches you and your answer is used
- [ ] Tests run by the bot, not reported by the model
- [ ] Summary and session ID reach Hermes
- [ ] OpenCode fixes it, Codex reviews the diff
- [ ] Give OpenHands one longer, multi-step task

Done when: OpenCode fixes it, Codex reports on the diff without editing,
OpenHands finishes its task, and you merge the branch.

## Phase 3: Evals to improve each harness

Goal: know how well each harness does its role, and whether a change helps.

- [ ] Coding: 10 to 15 tasks from your repos (fix, feature, refactor, tests)
- [ ] Review: diffs with planted bugs, plus clean diffs to count false alarms
- [ ] Long workflow: a few multi-step tasks with checkable end states
- [ ] Each has a starting commit, a prompt and a pass or fail check
- [ ] Keep the checks where the harness cannot read or edit them
- [ ] Run each task 3 times per harness, same model and limits
- [ ] Record pass rate, time, tokens, questions asked, diff size
- [ ] Baseline report per role, and transfer rules in routing.md

Improvement loop, one change at a time:

1. Read the failures and name the cause
2. Change one thing: instructions, brief, context size or settings
3. Rerun the evals
4. Keep the change only if results improve without breaking passing tasks

Hold back a few tasks that you never tune against, to check the gains are real.

The Saturday review starts here, once there are real records to read.
