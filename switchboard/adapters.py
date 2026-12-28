"""One adapter per harness. Each runs one turn and can resume its session."""

import asyncio
import json
import os
import shutil
import urllib.request
import uuid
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

    def add(self, text, images=(), urgent=False):
        self.count += 1
        item = {"type": "steer", "id": self.count, "text": text, "images": list(images),
                "urgent": urgent}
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
        return [item["text"] for item in self.waiting.values()]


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


class OpenCode(Sandboxed):
    name, label, may_use_ssh = "opencode", "OpenCode", True
    steers = True  # takes instructions mid-turn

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
        """Through a bridge, so instructions can be added while it works."""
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
            ["python3", "-u", "/bridge/opencode.py"], work, on_line, run_name,
            stdin=json.dumps(first) + "\n", attach=attach, bridge=BRIDGES, inbox=steering.inbox,
            env={"OPENCODE_CONFIG": "/state/opencode.json"})
        if code or errors_seen or not final:
            raise HarnessError("; ".join(errors_seen) or errors[-600:] or "no reply")
        return Result(final[-1], sid[0])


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
                  attach=None, steps=None):
        command = ["codex", "exec"] + (["resume"] if session_id else [])
        command += ["--json", "--skip-git-repo-check"]
        for image in images:
            command.append(f"--image=/attach/{image.name}")
        command += [session_id, "-"] if session_id else ["-"]
        texts, failures, sid = [], [], [session_id]

        async def on_line(line):
            try:
                event = json.loads(line)
            except ValueError:
                return
            item = event.get("item", {})
            if steps and item.get("type") == "command_execution":
                if event.get("type") == "item.started":
                    steps.started(item.get("id"), item.get("command", ""))
                elif event.get("type") == "item.completed":
                    steps.ended(item.get("id"), item.get("aggregated_output", ""))
            if event.get("type") == "thread.started":
                sid[0] = event["thread_id"]
            elif event.get("type") == "turn.failed":
                failures.append(event.get("error", {}).get("message", "turn failed")[:600])
            elif item.get("type") == "agent_message":
                texts.append(item.get("text", ""))
            elif event.get("type") == "item.started" and item.get("type") == "command_execution":
                await progress(f"running {item.get('command', '')}")

        code, errors = await self.execute(command, work, on_line, run_name,
                                          env={"CODEX_HOME": "/state"}, stdin=prompt,
                                          attach=attach)
        if code or failures or not texts:
            raise HarnessError("; ".join(failures) or errors[-600:] or "no reply")
        return Result(texts[-1], sid[0])


class JsonObjects:
    """OpenHands prints indented JSON objects between lines of plain text."""

    def __init__(self):
        self.buffer, self.decoder = "", json.JSONDecoder()

    def feed(self, text):
        self.buffer += text
        while True:
            start = self.buffer.find("{")
            if start < 0:
                self.buffer = ""
                return
            self.buffer = self.buffer[start:]
            try:
                value, end = self.decoder.raw_decode(self.buffer)
            except ValueError as error:
                # Incomplete objects wait for more text; a stray brace is skipped.
                if error.pos >= len(self.buffer.rstrip()) or "Unterminated" in error.msg:
                    return
                self.buffer = self.buffer[1:]
                continue
            self.buffer = self.buffer[end:]
            yield value


class OpenHands(Sandboxed):
    name, label, may_use_ssh = "openhands", "OpenHands", True
    sees_images = False

    async def run(self, session_id, prompt, work, progress, run_name, attach=None,
                  steps=None):
        command = ["openhands", "--headless", "--json", "--override-with-envs"]
        if session_id:
            command += ["--resume", session_id]
        (self.state / f"{run_name}.txt").write_text(prompt)
        command += ["-f", f"/state/{run_name}.txt"]
        objects, texts, sid = JsonObjects(), [], [session_id]

        async def on_line(line):
            if line.startswith("Conversation ID:"):
                sid[0] = str(uuid.UUID(line.split(":", 1)[1].strip()))
            for event in objects.feed(line):
                if steps and isinstance(event, dict) and event.get("kind") == "ObservationEvent":
                    seen = (event.get("observation") or {}).get("content") or []
                    steps.ended(event.get("tool_call_id"),
                                "".join(c.get("text", "") for c in seen))
                if not isinstance(event, dict) or event.get("source") != "agent":
                    continue
                if event.get("kind") == "ActionEvent":
                    action = event.get("action") or {}
                    if action.get("kind") == "FinishAction":
                        texts.append(action.get("message", ""))
                    else:
                        target = action.get("command") or action.get("path") or ""
                        if steps:
                            steps.started(event.get("tool_call_id"),
                                          f"{event.get('tool_name')} {target}")
                        await progress(f"{event.get('tool_name')} {target}".strip())
                elif event.get("kind") == "MessageEvent":
                    content = (event.get("llm_message") or {}).get("content") or []
                    texts.append("".join(c.get("text", "") for c in content))

        try:
            code, errors = await self.execute(
                command, work, on_line, run_name, attach=attach,
                env={"LLM_API_KEY": "local", "LLM_BASE_URL": MODEL_URL,
                     "LLM_MODEL": f"openai/{MODEL}", "OPENHANDS_SUPPRESS_BANNER": "1",
                     "PYTHONUNBUFFERED": "1"  # steps must be reported as they happen
                     })
        finally:
            (self.state / f"{run_name}.txt").unlink(missing_ok=True)
        if code or not texts:
            raise HarnessError(errors[-600:] or "no reply")
        return Result(texts[-1], sid[0])


def real_adapters(data):
    return {"hermes": Hermes(data), "opencode": OpenCode(data),
            "codex": Codex(data), "openhands": OpenHands(data)}
