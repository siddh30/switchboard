"""The interface every harness implements, and the echo stand-in."""

import uuid
from typing import Protocol


class Adapter(Protocol):
    label: str

    async def start(self, brief: str | None) -> str:
        """Open a session, optionally with background context. Return its ID."""

    async def add_context(self, session_id: str, brief: str) -> None:
        """Give an existing session background without asking it to act."""

    async def send(self, session_id: str, message: str) -> str:
        """Send a user message and return the reply."""

    async def summarize(self, session_id: str) -> str:
        """Summarize the session. Return an empty string if there is nothing yet."""


class EchoAdapter:
    """No model: repeats what you send, so the valve can be tested on its own."""

    def __init__(self, name, label, store):
        self.name, self.label, self.store = name, label, store

    async def start(self, brief):
        return f"{self.name}-{uuid.uuid4().hex[:6]}"

    async def add_context(self, session_id, brief):
        pass

    async def send(self, session_id, message):
        self.store.echo_append(session_id, message)
        count = len(self.store.echo_history(session_id))
        return f"[echo] {message}  (session {session_id}, message {count})"

    async def summarize(self, session_id):
        return "\n".join(f"- {m[:200]}" for m in self.store.echo_history(session_id)[-3:])


HARNESSES = {
    "hermes": "Hermes",
    "opencode": "OpenCode",
    "codex": "Codex",
    "openhands": "OpenHands",
}


def echo_adapters(store):
    return {name: EchoAdapter(name, label, store) for name, label in HARNESSES.items()}
