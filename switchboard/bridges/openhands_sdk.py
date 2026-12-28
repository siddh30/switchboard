"""Runs inside the task container: one OpenHands turn that can take more instructions.

Same protocol as the other bridges. OpenHands reads a message between its steps.
"""

import json
import os
import signal
import sys
import threading
import uuid

from openhands.sdk import LLM, Conversation
from openhands.tools.preset.default import get_default_agent

out = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)  # anything the library prints goes to stderr, not into the protocol
lock = threading.Lock()


def emit(kind, **fields):
    with lock:
        print(json.dumps({"type": kind, **fields}), file=out, flush=True)


def words(content):
    return "".join(getattr(part, "text", "") for part in content or [])


def stop_commands():
    """End what the terminal is running, but not the terminal itself."""
    parents = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/stat") as stat:
                    parents[int(entry)] = int(stat.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError):
                continue
    shells = {pid for pid, parent in parents.items() if parent == os.getpid()}
    for pid in parents:
        above = parents[pid]
        while above in parents and above != os.getpid():
            if above in shells:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
                break
            above = parents[above]


def main():
    first = json.loads(sys.stdin.readline())
    replies = []

    def watch(event):
        kind = type(event).__name__
        if kind == "ActionEvent":
            action = event.action
            if type(action).__name__ == "FinishAction":
                replies.append(action.message)
            elif action is not None:
                target = getattr(action, "command", "") or getattr(action, "path", "")
                emit("progress", text=f"{event.tool_name} {target}".strip())
        elif kind == "MessageEvent" and event.source == "agent":
            text = words(event.llm_message.content)
            if text:
                replies.append(text)

    llm = LLM(model=os.environ["LLM_MODEL"], base_url=os.environ["LLM_BASE_URL"],
              api_key=os.environ["LLM_API_KEY"])
    options = {"agent": get_default_agent(llm=llm, cli_mode=True), "workspace": "/work",
               "persistence_dir": "/state/.openhands/conversations", "callbacks": [watch],
               "visualizer": None}
    wanted = first.get("session")
    try:
        conversation = Conversation(conversation_id=uuid.UUID(wanted) if wanted else None,
                                    **options)
    except Exception as error:  # an older session this agent can't reopen
        print(f"starting a new conversation: {error}", file=sys.stderr)
        conversation = Conversation(**options)
    emit("session", id=str(conversation.id))
    conversation.send_message(first["text"])
    sent = threading.Event()

    def listen():
        for line in sys.stdin:
            message = json.loads(line)
            # First: sending waits for the running step, which this may have to end.
            if message.get("urgent"):
                stop_commands()
            if message.get("text"):
                conversation.send_message(message["text"])
                sent.set()
                emit("steered", id=message["id"])

    threading.Thread(target=listen, daemon=True).start()
    try:
        while True:
            sent.clear()
            conversation.run()
            if not sent.is_set():  # nothing arrived as it was finishing
                break
    except Exception as error:
        emit("error", text=str(error)[:600])
        return
    finally:
        conversation.close()
    if replies:
        emit("reply", text=replies[-1])
    else:
        emit("error", text="no reply")


if __name__ == "__main__":
    main()
