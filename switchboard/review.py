"""The weekly review: what happened, and what routing notes would help. You approve them."""

import asyncio
import json
import shutil
import time
import urllib.request
from pathlib import Path

from .adapters import MODEL, MODEL_URL

PROMPT = """You review one week of how a user's messages were routed between coding agents.
Hermes handles chat. OpenCode writes code, Codex reviews, OpenHands does long multi-step work.
Look for wrong routes: offers the user declined, quick resets after a transfer, readings the user
overrode, failed tests. Only draw a conclusion the records support; a quiet week needs no change.

Answer in exactly this form:
REPORT:
<at most 6 short bullet points>
NOTES:
<the complete routing notes to use from now on: at most 12 short rules, keeping current ones that
still hold. Write NONE if nothing should change.>"""


def records(journal, since):
    """The week's entries, newest last."""
    if not Path(journal).exists():
        return []
    entries = []
    for line in Path(journal).read_text().splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("at", 0) >= since:
            entries.append(entry)
    return entries


def _ask(text):
    body = {"model": MODEL, "temperature": 0.3, "max_tokens": 6000,
            "chat_template_kwargs": {"enable_thinking": True},
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]}
    request = urllib.request.Request(f"{MODEL_URL}/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        content = json.load(response)["choices"][0]["message"]["content"] or ""
    return content.split("</think>")[-1].strip()


async def ask(text):
    return await asyncio.to_thread(_ask, text)


class Review:
    def __init__(self, data, ask=ask):
        self.data, self.ask = Path(data), ask
        self.journal = self.data / "intent.jsonl"
        self.notes = self.data / "routing.md"
        self.folder = self.data / "reviews"

    def done_today(self):
        return (self.folder / f"{time.strftime('%Y-%m-%d')}.md").exists()

    async def run(self, days=7):
        """Returns (report, proposed notes or None). Nothing is applied."""
        entries = records(self.journal, time.time() - days * 86400)
        if not entries:
            report, notes = "Nothing was recorded this week.", None
        else:
            lines = "\n".join(json.dumps({k: v for k, v in e.items()
                                          if k not in ("at", "thread", "context")})[:300]
                              for e in entries[-200:])
            current = self.notes.read_text() if self.notes.exists() else "none"
            answer = await self.ask(f"Current notes:\n{current}\n\nRecords:\n{lines}")
            report, _, notes = answer.partition("NOTES:")
            report = report.replace("REPORT:", "").strip() or "The model gave no report."
            notes = notes.strip()
            if not notes or notes.upper().startswith("NONE"):
                notes = None
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{time.strftime('%Y-%m-%d')}.md").write_text(
            f"{report}\n\nProposed notes:\n{notes or 'no change'}\n")
        return report, notes

    def apply(self, notes):
        """Keeps the previous notes beside the new ones."""
        if self.notes.exists():
            shutil.copy(self.notes, self.data / "routing.md.bak")
        self.notes.write_text(notes.strip() + "\n")
