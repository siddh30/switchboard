"""Build the valve from environment settings. Used by the bot and the terminal."""

import json
import os
from pathlib import Path

from dotenv import load_dotenv


def build_valve():
    load_dotenv()
    from .adapters import real_adapters
    from .store import Store
    from .valve import Valve
    from .workspace import Workspaces

    from . import intent

    data = Path(os.getenv("SWITCHBOARD_DATA", "~/.local/share/switchboard")).expanduser()
    data.mkdir(parents=True, exist_ok=True)
    tests_file = data / "tests.json"
    tests = json.loads(tests_file.read_text()) if tests_file.exists() else {}
    return Valve(
        Store(str(data / "switchboard.db")), real_adapters(data),
        Workspaces(os.getenv("SWITCHBOARD_PROJECTS", "~/projects/switchboard"), data), tests,
        environment=data / "environment.md", files_dir=data / "files",
        intent=intent.read, recall=intent.match, journal=data / "intent.jsonl",
        routing=data / "routing.md")
