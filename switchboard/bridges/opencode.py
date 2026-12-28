"""Runs inside the task container: one OpenCode turn that can take more instructions.

stdin, one JSON object per line:  {"type": "prompt", "text", "session", "images"}
                                  {"type": "steer", "id", "text", "images", "urgent"}
                                  {"type": "interrupt", "id"}
stdout, one JSON object per line: session, progress, steered, reply, error
"""

import base64
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.request

PASSWORD = secrets.token_urlsafe(24)  # containers share the host network
AUTH = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
lock = threading.Lock()
urgent = []  # instructions to send as soon as the stopped turn returns
STOPPED = "\n(I stopped you. Do not run the stopped step again unless I ask.)"


def emit(kind, **fields):
    with lock:
        print(json.dumps({"type": kind, **fields}), flush=True)


def serve():
    """A private server on a free port."""
    process = subprocess.Popen(
        ["opencode", "serve", "--port", "0", "--hostname", "127.0.0.1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={**os.environ, "OPENCODE_SERVER_PASSWORD": PASSWORD})
    for line in process.stdout:
        found = re.search(r"http://127\.0\.0\.1:\d+", line)
        if found:
            threading.Thread(target=lambda: all(process.stdout), daemon=True).start()
            return process, found.group(0)
    raise RuntimeError("OpenCode's server did not start")


def request(url, body=None):
    return urllib.request.Request(
        url, None if body is None else json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": AUTH})


def call(url, body=None, timeout=60):
    with urllib.request.urlopen(request(url, body), timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def parts(message):
    result = [{"type": "text", "text": message["text"]}]
    for path in message.get("images") or []:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as image:
            data = base64.b64encode(image.read()).decode()
        result.append({"type": "file", "mime": mime, "filename": os.path.basename(path),
                       "url": f"data:{mime};base64,{data}"})
    return result


def watch(base, session):
    """Report each tool call once, as it starts."""
    seen = set()
    with urllib.request.urlopen(request(f"{base}/event"), timeout=None) as stream:
        for line in stream:
            if not line.startswith(b"data:"):
                continue
            part = json.loads(line[5:]).get("properties", {}).get("part", {})
            state = part.get("state", {})
            detail = state.get("input") or {}
            if (part.get("type") == "tool" and part.get("sessionID") == session and detail
                    and part.get("callID") not in seen):
                seen.add(part.get("callID"))
                target = detail.get("filePath") or detail.get("command") or ""
                emit("progress", text=f"{part.get('tool')} {target}".strip())


def listen(base, session):
    """Pass on instructions that arrive while the turn is running."""
    for line in sys.stdin:
        message = json.loads(line)
        try:
            if message.get("urgent"):
                text = message.get("text") or "Stop that and follow my latest message."
                urgent.append({**message, "text": text + STOPPED})
                call(f"{base}/session/{session}/abort", {})
            else:
                call(f"{base}/session/{session}/prompt_async", {"parts": parts(message)})
        except OSError:
            continue  # not acknowledged, so Switchboard runs it as the next turn
        emit("steered", id=message["id"])


def main():
    first = json.loads(sys.stdin.readline())
    server, base = serve()
    try:
        session = first.get("session") or call(f"{base}/session", {})["id"]
        emit("session", id=session)
        threading.Thread(target=watch, args=(base, session), daemon=True).start()
        threading.Thread(target=listen, args=(base, session), daemon=True).start()
        message, answer = first, None
        while message:
            try:
                answer = call(f"{base}/session/{session}/message", {"parts": parts(message)},
                              timeout=None)
            except OSError:
                if not urgent:
                    raise
            # An instruction that landed as the turn ended starts another; let it finish.
            time.sleep(1)
            while (not urgent and
                   call(f"{base}/session/status").get(session, {}).get("type") == "busy"):
                time.sleep(1)
            message = urgent.pop(0) if urgent else None
        messages = call(f"{base}/session/{session}/message")
        if messages and messages[-1]["info"]["role"] == "assistant":
            answer = messages[-1]
        error = answer["info"].get("error")
        texts = [p["text"] for p in answer["parts"] if p["type"] == "text" and p.get("text")]
        if error:
            emit("error", text=json.dumps(error)[:600])
        elif not texts:
            emit("error", text="no reply")
        else:
            emit("reply", text=texts[-1])
    except Exception as error:
        emit("error", text=str(error)[:600])
    finally:
        server.kill()


if __name__ == "__main__":
    main()
