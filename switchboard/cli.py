"""Drive the valve from a terminal, without Discord:  python -m switchboard.cli"""

import asyncio
import sys

from .config import build_valve


async def show(line):
    print(f"  · {line[:150]}", flush=True)


async def handle(valve, thread, line):
    command, _, rest = line.partition(" ")
    words = rest.split()
    if command.startswith("/transfer-to-"):
        replies = await valve.transfer(thread, command.removeprefix("/transfer-to-"),
                                       fresh="fresh" in words, progress=show)
    elif command == "/delegate" and len(words) > 1:
        replies = await valve.delegate(thread, words[0], rest.split(" ", 1)[1], progress=show)
    elif command == "/task-complete":
        replies = await valve.task_complete(thread, progress=show)
    elif command == "/reset-harness":
        replies = await valve.reset_harness(thread)
    elif command == "/reset-session":
        replies = await valve.reset_session(thread)
    elif command == "/new-task":
        replies = await valve.new_task(thread)
    elif command == "/resume":
        number = int(words[0].removeprefix("t-")) if words else None
        replies = await valve.resume(thread, number)
    elif command == "/repo":
        replies = await valve.choose_repo(thread, words[0] if words else None, "new" in words[1:])
    elif command == "/status":
        print(valve.status(thread))
        return
    else:
        replies = await valve.message(thread, line, progress=show)
    replies = list(replies)
    for reply in replies:
        if reply.then:  # the list grows while we walk it, so the answer is printed too
            replies += await valve.message(thread, reply.then, progress=show, read=False)
        print(f"[{valve.label(reply.speaker)}] {reply.text}")
        for number, title in reply.tasks or []:
            print(f"  (/resume {number} for {title})")
        if reply.route_back:
            print("  (say yes to check with Hermes, or no to stay)")
        if reply.suggestion:
            print(f"  (suggests {reply.suggestion[0]}: {reply.suggestion[1]})")


async def main():
    valve = build_valve()
    for line in sys.stdin:
        if line.strip():
            print(f"> {line.strip()}", flush=True)
            await handle(valve, "terminal", line.strip())


if __name__ == "__main__":
    asyncio.run(main())
