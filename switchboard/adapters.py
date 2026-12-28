"""One adapter per harness. Each runs one turn and can resume its session."""

import asyncio
import json
import os
import shutil
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import sandbox

MODEL = os.getenv("SWITCHBOARD_MODEL", "Qwen4-35B-A3B")
MODEL_URL = os.getenv("SWITCHBOARD_MODEL_URL", "http://127.0.0.1:8000/v1")
TURN_TIMEOUT = int(os.getenv("SWITCHBOARD_TURN_TIMEOUT", "1800"))
# No terminal, file, code execution, delegation or scheduled jobs: Hermes never does
# another harness's work.
HERMES_TOOLSETS = os.getenv("SWITCHBOARD_HERMES_TOOLSETS",
                            "web,browser,vision,image_gen,skills,todo,memory,session_search")


BRIDGES = Path(__file__).parent / "bridges"


class Steering:
    """Instructions for a turn that is already running."""

    def __init__(self):
        self.inbox, self.waiting, self.count = asyncio.Queue(), {}, 0
        self.running, self.finished = {}, []  # steps under way; (step, result) once done

    def add(self, text, images=(), urgent=False, raw=None):
        self.count += 1
        item = {"type": "steer", "id": self.count, "text": text, "images": list(images),
                "urgent": urgent, "raw": raw or text}
        self.waiting[self.count] = item  # until the harness acknowledges it
        self.inbox.put_nowait(item)

    def interrupt(self):
        """Cut the current step short; carries no new text."""
        self.count += 1
        self.inbox.put_nowait({"type": "interrupt", "id": self.count, "text": "", "images": [],
                               "urgent": True})

    def started(self, key, label):
        self.running[key] = label

    def ended(self, key, output=""):
        label = self.running.pop(key, None)
        if label:
            self.finished.append((label, str(output)))

    def unread(self):
        return [item["raw"] for item in self.waiting.values()]


class HarnessError(Exception):
    pass


@dataclass
class Result:
    text: str
    session_id: str


def model_up():
    try:
        with urllib.request.urlopen(f"{MODEL_URL}/models", timeout=5):
            return True
    except OSError:
        return False


async def stream(args, stdin, on_line, timeout, on_stop, inbox=None):
    """Feed stdout to on_line. Kills the run on timeout or cancel.

    With an inbox, stdin stays open and each item is sent as a JSON line."""
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=sandbox.LINE_LIMIT, start_new_session=True)

    async def feed():
        while not process.stdin.is_closing():
            item = await inbox.get()
            process.stdin.write((json.dumps(item) + "\n").encode())

    async def pump():
        if stdin:
            process.stdin.write(stdin.encode())
        feeder = asyncio.create_task(feed()) if inbox else None
        if not feeder:
            process.stdin.close()
        errors = asyncio.create_task(process.stderr.read())
        async for line in process.stdout:
            await on_line(line.decode(errors="replace"))
        await process.wait()
        if feeder:
            feeder.cancel()
        return (await errors).decode(errors="replace")

    try:
        errors = await asyncio.wait_for(pump(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as error:
        await on_stop(process)
        if isinstance(error, asyncio.CancelledError):
            raise
        raise HarnessError(f"stopped after {timeout // 60} minutes") from None
    return process.returncode, errors


class Hermes:
    """The real Hermes, on the host so it keeps its memory and sessions."""

    label, sandboxed, read_only = "Hermes", False, False

    def __init__(self, data):
        self.cwd = Path(data) / "hermes-cwd"
        self.cwd.mkdir(parents=True, exist_ok=True)
        # With access switched on, Hermes can look around and run commands on the host.
        self.full_access = os.getenv("SWITCHBOARD_SSH") == "1"
        self.toolsets = HERMES_TOOLSETS + (",terminal,file" if self.full_access else "")

    async def ready(self):
        return shutil.which("hermes") is not None and await asyncio.to_thread(model_up)

    async def run(self, session_id, prompt, work, progress, run_name, images=(),
                  attach=None, steps=None):
        args = ["hermes", "chat", "--query-file", "-", "--format", "stream-json",
                "--in", str(self.cwd), "-t", self.toolsets]
        if session_id:
            args += ["--resume", session_id]
        if images:  # this mode has no --image flag; its vision tool opens local files
            prompt += ("\n\nLook at these images with your vision tool before answering: "
                       + ", ".join(map(str, images)))
        final = {}

        async def on_line(line):
            try:
                event = json.loads(line)
            except ValueError:
                return
            if event.get("type") == "result":
                final.update(event)
            elif event.get("type") == "tool_result" and steps:
                steps.ended(event.get("tool_call_id"), event.get("output", ""))
            elif event.get("type") == "tool_use":
                if steps:
                    steps.started(event.get("tool_call_id"),
                                  f"{event.get('name')} {json.dumps(event.get('input'))[:200]}")
                await progress(f"using {event.get('name') or event.get('tool_name') or 'a tool'}")

        async def stop(process):
            process.kill()

        code, errors = await stream(args, prompt, on_line, TURN_TIMEOUT, stop)
        if code or not final or final.get("exit_code"):
            raise HarnessError(final.get("error") or errors[-600:] or "no result")
        return Result(final.get("text", ""), final.get("session_id") or session_id)


class Sandboxed:
    sandboxed, read_only, may_use_ssh = True, False, False

    def __init__(self, data):
        self.state = Path(data) / "state" / self.name
        self.state.mkdir(parents=True, exist_ok=True)
        # Off unless you opt in: with SSH the container is no longer a boundary.
        wanted = self.may_use_ssh and os.getenv("SWITCHBOARD_SSH") == "1"
        self.ssh = Path(data) / "ssh" if wanted else None
        self.configure()

    def configure(self):
        pass

    async def ready(self):
        process = await asyncio.create_subprocess_exec(
            "docker", "image", "inspect", sandbox.IMAGE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        return await process.wait() == 0 and await asyncio.to_thread(model_up)

    async def execute(self, command, work, on_line, run_name, env=None, stdin=None,
                      attach=None, bridge=None, inbox=None):
        args = sandbox.argv(run_name, command, work, state=self.state, bridge=bridge,
                            read_only=self.read_only, env=env, ssh=self.ssh,
                            attach=attach)

        async def stop(process):
            await sandbox.kill(run_name)
            process.kill()

        return await stream(args, stdin, on_line, TURN_TIMEOUT, stop, inbox)


    steers = True  # every bridge takes instructions mid-turn

    async def bridged(self, script, session_id, prompt, work, progress, run_name, steering,
                      images=(), attach=None, env=None, python="python3"):
        """One turn through bridges/<script>, which speaks the same protocol for every harness."""
        steering = steering or Steering()
        final, errors_seen, sid = [], [], [session_id]

        async def on_line(line):
            try:
                event = json.loads(line)
                kind = event["type"]
            except (ValueError, KeyError, TypeError):
                return
            if kind == "session":
                sid[0] = event["id"]
            elif kind == "progress":
                await progress(event["text"])
            elif kind == "steered":
                steering.waiting.pop(event["id"], None)
                await progress("read your new instruction")
            elif kind == "reply":
                final.append(event["text"])
            elif kind == "error":
                errors_seen.append(event["text"])

        first = {"type": "prompt", "text": prompt, "session": session_id,
                 "images": [f"/attach/{image.name}" for image in images]}
        code, errors = await self.execute(
            [python, "-u", f"/bridge/{script}"], work, on_line, run_name,
            stdin=json.dumps(first) + "\n", attach=attach, bridge=BRIDGES,
            inbox=steering.inbox, env=env)
        if code or errors_seen or not final:
            raise HarnessError("; ".join(errors_seen) or errors[-600:] or "no reply")
        return Result(final[-1], sid[0])


class OpenCode(Sandboxed):
    name, label, may_use_ssh = "opencode", "OpenCode", True

    def configure(self):
        config = {
            "$schema": "https://opencode.ai/config.json", "model": f"spark/{MODEL}",
            "share": "disabled", "autoupdate": False,
            "provider": {"spark": {
                "npm": "@ai-sdk/openai-compatible", "name": "Spark",
                "options": {"baseURL": MODEL_URL, "apiKey": "local"},
                "models": {MODEL: {"name": MODEL, "tool_call": True,
                                   "attachment": True,
                                   "modalities": {"input": ["text", "image"], "output": ["text"]},
                                   "limit": {"context": 200000, "output": 16000}}}}},
            # Nobody is there to answer a prompt; the container is the boundary.
            "permission": {"*": "allow", "question": "deny"},
        }
        (self.state / "opencode.json").write_text(json.dumps(config, indent=1))

    async def run(self, session_id, prompt, work, progress, run_name, images=(),
                  attach=None, steering=None):
        return await self.bridged(
            "opencode.py", session_id, prompt, work, progress, run_name, steering, images,
            attach, env={"OPENCODE_CONFIG": "/state/opencode.json"})


class Codex(Sandboxed):
    """Reviewer. The task folder is mounted read-only, so it cannot edit."""

    name, label, read_only, may_use_ssh = "codex", "Codex", True, True

    def configure(self):
        (self.state / "config.toml").write_text(
            f'model = "{MODEL}"\nmodel_provider = "spark"\n'
            'web_search = "disabled"\napproval_policy = "never"\n'
            '# The container is the sandbox.\nsandbox_mode = "danger-full-access"\n'
            f'[model_providers.spark]\nname = "spark"\nbase_url = "{MODEL_URL}"\n'
            'wire_api = "responses"\n')

    async def run(self, session_id, prompt, work, progress, run_name, images=(),
                  attach=None, steering=None):
        return await self.bridged(
            "codex.py", session_id, prompt, work, progress, run_name, steering, images, attach,
            env={"CODEX_HOME": "/state"})


class OpenHands(Sandboxed):
    name, label, may_use_ssh = "openhands", "OpenHands", True
    sees_images = False

    async def run(self, session_id, prompt, work, progress, run_name, attach=None,
                  steering=None):
        return await self.bridged(
            "openhands_sdk.py", session_id, prompt, work, progress, run_name, steering,
            attach=attach, python="/opt/uv-tools/openhands/bin/python",
            env={"LLM_API_KEY": "local", "LLM_BASE_URL": MODEL_URL,
                 "LLM_MODEL": f"openai/{MODEL}", "OPENHANDS_SUPPRESS_BANNER": "1",
                 "PYTHONUNBUFFERED": "1"})


def real_adapters(data):
    return {"hermes": Hermes(data), "opencode": OpenCode(data),
            "codex": Codex(data), "openhands": OpenHands(data)}
