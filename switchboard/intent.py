"""What does this message ask for? The local model decides; keywords don't."""

import asyncio
import json
import logging
import re
import urllib.request

from .adapters import MODEL, MODEL_URL

log = logging.getLogger(__name__)
LABELS = re.compile(r"RESUME|REVIEW|CODE|INTERRUPT|ADD|PAST|CHAT")
PROMPT = """You read one chat message to an assistant that runs coding tasks, and say what the user wants.
First decide what the message is about, using the context. Answer with one label only.

RESUME     they want to go back to one of THEIR earlier tasks and carry on with it.
PAST       they ask about earlier work of theirs: what was done, whether something was worked
           on before, how it ended. A question, not a request to carry on.
CODE       they want code written or fixed now.
REVIEW     they want existing code or changes checked now.
INTERRUPT  only while something is running: the current action is wrong or harmful and must halt
           right now (a warning about what is about to happen counts).
ADD        only while something is running: a change, addition or removal to the job that can be
           applied after the current step. Words like stop or cancel about PART of the job, or
           about what to do later, are ADD.
CHAT       anything else: other questions, explanations, research.

Examples:
"remove step three from the plan" (running) -> ADD
"don't! that drops the production table" (running) -> INTERRUPT
"once it finishes, pause so I can check" (running) -> ADD
"keep digging into the pricing research" -> CHAT
"let's finish what we began on the parser" -> RESUME
"did we ever work on a login page?" -> PAST
"what have we done so far?" -> PAST"""

MATCH = """You are given the user's task records and one message from them. Which tasks is the message
about? Answer with their numbers like t-004, best first, at most 3, separated by commas. Judge by
meaning, not exact words. When several fit about equally, put those marked this thread first. If
none really matches, answer NONE."""


def _complete(system, user):
    body = {"model": MODEL, "temperature": 0.3, "max_tokens": 1500,
            "chat_template_kwargs": {"enable_thinking": True},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    request = urllib.request.Request(f"{MODEL_URL}/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        content = json.load(response)["choices"][0]["message"]["content"] or ""
    return content.split("</think>")[-1]


def _ask(context, text):
    found = LABELS.search(_complete(PROMPT, f"{context}\nMessage: {text[:2000]}"))
    return found.group(0) if found else "CHAT"


async def read(context, text):
    """One label. If the model can't be asked, the message just goes through."""
    try:
        return await asyncio.to_thread(_ask, context, text)
    except Exception:
        log.warning("could not read intent", exc_info=True)
        return "CHAT"


async def match(records, text):
    """Task numbers the message is about, [] for none, None if the model can't be asked."""
    try:
        answer = await asyncio.to_thread(_complete, MATCH, f"{records}\n\nMessage: {text[:2000]}")
    except Exception:
        log.warning("could not search the tasks", exc_info=True)
        return None
    numbers = [int(n) for n in re.findall(r"t-0*(\d+)", answer)]
    return numbers[:3] if numbers or "NONE" in answer else None
