"""Runs inside the task container: one Codex turn that can take more instructions.

Same protocol as the other bridges. It talks to `codex app-server`: a message sent
mid-turn is read after the running command finishes.
"""

import json
import os
import queue
import subprocess
import sys
import threading

STOPPED = "\n(I stopped you. Do not run the stopped step again unless I ask.)"


def emit(kind, **fields):
    print(json.dumps({"type": kind, **fields}), flush=True)


def inputs(message, text=None):
    result = [{"type": "text", "text": text or message["text"]}]
    result += [{"type": "localImage", "path": path} for path in message.get("images") or []]
    return result


class Server:
    def __init__(self, events):
        self.process = subprocess.Popen(
            ["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, env={**os.environ})
        self.events, self.count = events, 0

        def read():
            for line in self.process.stdout:
                if line.startswith("{"):
                    events.put(("server", json.loads(line)))
            events.put(("closed", None))

        threading.Thread(target=read, daemon=True).start()

    def send(self, method, params=None, notify=False):
        message = {"method": method, "params": params or {}}
        if not notify:
            self.count += 1
            message["id"] = self.count
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return self.count

    def request(self, method, params=None):
        """Send and wait; used only before the turn starts."""
        wanted = self.send(method, params)
        while True:
            source, message = self.events.get(timeout=120)
            if source == "closed":
                raise RuntimeError("Codex closed")
            if source == "stdin":
                self.events.put((source, message))  # handle it once the turn is running
                continue
            if message.get("id") == wanted and "method" not in message:
                if "error" in message:
                    raise RuntimeError(json.dumps(message["error"])[:600])
                return message["result"]


def main():
    first = json.loads(sys.stdin.readline())
    events = queue.Queue()
    server = Server(events)
    server.request("initialize", {"clientInfo": {"name": "switchboard", "version": "1"}})
    server.send("initialized", notify=True)
    if first.get("session"):
        thread = server.request("thread/resume", {"threadId": first["session"]})["thread"]["id"]
    else:
        thread = server.request("thread/start", {"cwd": "/work"})["thread"]["id"]
    emit("session", id=thread)

    def start(items):
        return server.request("turn/start", {"threadId": thread, "input": items})["turn"]["id"]

    def listen():
        for line in sys.stdin:
            events.put(("stdin", json.loads(line)))

    turn = start(inputs(first))
    threading.Thread(target=listen, daemon=True).start()
    reply, steering, urgent = None, {}, []
    while True:
        source, message = events.get()
        if source == "closed":
            raise RuntimeError("Codex closed before answering")
        if source == "stdin":
            text = message.get("text") or "Stop that and follow my latest message."
            if message.get("urgent"):
                urgent.append(inputs(message, text + STOPPED))
                if message.get("text"):
                    emit("steered", id=message["id"])
                server.send("turn/interrupt", {"threadId": thread, "turnId": turn})
            else:
                request = server.send("turn/steer", {"threadId": thread, "expectedTurnId": turn,
                                                     "input": inputs(message)})
                steering[request] = message["id"]
            continue
        if "method" not in message:  # the answer to a steer
            waiting = steering.pop(message.get("id"), None)
            if waiting is not None and "result" in message:
                emit("steered", id=waiting)  # otherwise Switchboard runs it next
            continue
        method, params = message["method"], message.get("params", {})
        item = params.get("item", {})
        if method == "item/started" and item.get("type") == "commandExecution":
            emit("progress", text=f"running {item.get('command', '')}")
        elif method == "item/completed" and item.get("type") == "agentMessage":
            reply = item.get("text") or reply
        elif method == "turn/completed":
            done = params.get("turn", {})
            if urgent:
                turn, reply = start(sum(urgent, [])), None
                urgent.clear()
                continue
            if done.get("status") == "failed":
                emit("error", text=json.dumps(done.get("error"))[:600])
            elif reply:
                emit("reply", text=reply)
            else:
                emit("error", text="no reply")
            break
    server.process.kill()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        emit("error", text=str(error)[:600])
