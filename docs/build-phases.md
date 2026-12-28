# Build phases

All three phases are built. Design: [design.md](design.md)

## Phase 1: Every harness reachable through the valve

Goal: from one Discord thread, switch to any harness and back.

- [x] Bot with an access list and SQLite state
- [x] Transfer, `/task-complete`, `/reset-harness`, `/status`
- [x] Transfer notice, a name and colour per harness, a status message
- [x] A failed transfer leaves you where you were
- [x] Hermes adapter (the default)
- [x] Hermes has no sub-agent or code tools, and no terminal unless full access is on
- [x] Hermes can delegate through the valve, after you approve
- [x] Asked to fix code, Hermes suggests a transfer
- [x] OpenCode adapter
- [x] Codex adapter (review, read-only) on the local model
- [x] OpenHands adapter (long tasks, sandboxed)

## Phase 2: Real tasks

Goal: a change goes from a chat message to a branch you can merge.

- [x] A clone and branch per task
- [x] A time limit on every turn
- [x] Progress message while a harness works
- [x] Follow-ups and mid-task instructions reach the harness
- [x] Project tests run by Switchboard, not reported by the model
- [x] Summary and saved session kept for later
- [x] A task picked back up with its harness conversation

## Phase 3: Checks and learning

Goal: know that each harness still does its job after a change.

- [x] Live check per harness: fix a bug, review a planted bug, follow several steps
- [x] Each specialist adapts to a message sent mid-task
- [x] Intent reading scored against written cases
- [x] Weekly review of routing, applied only if you approve

## Ideas for later

- A larger benchmark per role, repeated runs, with pass rate, time and tokens
- Tasks held back from tuning, to check that gains are real
