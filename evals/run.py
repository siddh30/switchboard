"""Live checks of each harness against the real model, in throwaway folders.

    uv run python -m evals.run                 everything
    uv run python -m evals.run codex intent    just these

Run it after upgrading a harness, the model or vLLM.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from switchboard import intent
from switchboard.adapters import Steering, real_adapters
from switchboard.prompts import INSTRUCTIONS, MIDTASK, SUGGESTION

CASES = Path(__file__).with_name("intent_cases.json")
BROKEN = "def add(a, b):\n    return a - b\n"


async def quiet(_):
    pass


def project(files):
    folder = Path(tempfile.mkdtemp())
    for name, text in files.items():
        (folder / name).write_text(text)
    subprocess.run("git init -q && git add -A && git -c user.name=e -c user.email=e@e commit --allow-empty -qm x",
                   shell=True, cwd=folder, check=True)
    return folder


async def turn(adapter, name, prompt, work=None, session=None, steering=None, progress=quiet):
    extra = {"steering": steering} if steering else {}
    text = f"{INSTRUCTIONS[name].format(base='HEAD')}\n\nThe user's message:\n{prompt}"
    return await adapter.run(session, text if session is None else prompt, work, progress,
                             f"sb-eval-{name}-{time.time_ns()}", **extra)


async def fixes_a_bug(adapter, name):
    work = project({"calc.py": BROKEN})
    await turn(adapter, name, "The add function in calc.py is wrong. Fix it.", work)
    return "a + b" in (work / "calc.py").read_text()


async def finds_a_bug(adapter, name):
    result = await turn(adapter, name, "Review calc.py.", project({"calc.py": BROKEN}))
    return "a - b" in result.text or "subtract" in result.text.lower()


async def does_several_steps(adapter, name):
    work = project({"numbers.txt": "3\n4\n5\n"})
    await turn(adapter, name, "Add up the numbers in numbers.txt, write the total to total.txt, "
                              "then write double the total to double.txt.", work)
    read = lambda f: (work / f).read_text().strip() if (work / f).exists() else ""
    return (read("total.txt"), read("double.txt")) == ("12", "24")


async def offers_coding_work(adapter, name):
    asked = await turn(adapter, name, "Please fix the failing test in my demo project.")
    chat = await turn(adapter, name, "What is a good name for a cat?")
    return bool(SUGGESTION.search(asked.text)) and not SUGGESTION.search(chat.text)


async def remembers(adapter, name):
    work = project({}) if adapter.sandboxed else None
    first = await turn(adapter, name, "Remember the code word KIWI. Reply with: ok", work)
    again = await turn(adapter, name, "What was the code word?", work, first.session_id)
    return "kiwi" in again.text.lower()


async def adapts_mid_task(adapter, name):
    steering, sent = Steering(), asyncio.Event()

    async def watch(line):
        if "sleep" in line and not sent.is_set():
            sent.set()
            await asyncio.sleep(2)
            steering.add(MIDTASK + "Reply with the single word BANANA instead.")

    result = await turn(adapter, name, "Run the shell command `sleep 15`, then reply with the "
                                       "single word APPLE.", project({}), None, steering, watch)
    return "banana" in result.text.lower()


async def reads_intent():
    cases = json.loads(CASES.read_text())
    right = 0
    for case in cases:
        context = cases and ("Running now: bash rm -rf build/ (job: clean the project)."
                             if case["running"] else "Nothing is running.")
        context += "\nEarlier tasks: t-003 fix failing tests in demo; t-006 add a licence."
        got = await intent.read(context, case["text"])
        right += got == case["label"]
        if got != case["label"]:
            print(f"      {case['text']!r}: wanted {case['label']}, read {got}")
    return right >= 0.9 * len(cases), f"{right}/{len(cases)}"


CHECKS = {
    "hermes": [offers_coding_work, remembers],
    "opencode": [fixes_a_bug, remembers, adapts_mid_task],
    "codex": [finds_a_bug, remembers, adapts_mid_task],
    "openhands": [does_several_steps, remembers, adapts_mid_task],
}


async def main(wanted):
    os.environ["SWITCHBOARD_SSH"] = "0"  # throwaway folders need no access to your machines
    adapters = real_adapters(Path(tempfile.mkdtemp()))
    failed = 0
    for name in wanted or [*CHECKS, "intent"]:
        for check in CHECKS.get(name, [reads_intent]):
            start, detail = time.time(), ""
            try:
                passed = await (check(adapters[name], name) if name in CHECKS else check())
                if isinstance(passed, tuple):
                    passed, detail = passed
            except Exception as error:
                passed, detail = False, str(error)[-200:]
            failed += not passed
            print(f"{'PASS' if passed else 'FAIL'}  {name:10} {check.__name__:20} "
                  f"{time.time() - start:5.1f}s  {detail}", flush=True)
    return failed


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main(sys.argv[1:])) else 0)
