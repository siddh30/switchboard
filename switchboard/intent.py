"""What does this message ask for? The local model decides; keywords don't."""

import asyncio
import json
import logging
import re
import urllib.request

from .adapters import MODEL, MODEL_URL

log = logging.getLogger(__name__)
LABELS = re.compile(r"RESUME|REVIEW|CODE|INTERRUPT|ADD|CHAT")
PROMPT = """You read one chat message to an assistant that runs coding tasks, and say what the user wants.
First decide what the message is about, using the context. Answer with one label only.

RESUME     they want to go back to one of THEIR earlier tasks listed in the context.
CODE       they want code written or fixed now.
REVIEW     they want existing code or changes checked now.
INTERRUPT  only while something is running: the current action is wrong or harmful and must halt
           right now (a warning about what is about to happen counts).
ADD        only while something is running: a change, addition or removal to the job that can be
           applied after the current step. Words like stop or cancel about PART of the job, or
           about what to do later, are ADD.
CHAT       anything else: questions, explanations, research, what happened before.

Examples:
"remove step three from the plan" (running) -> ADD
"don't! that drops the production table" (running) -> INTERRUPT
"once it finishes, pause so I can check" (running) -> ADD
"keep digging into the pricing research" -> CHAT
"let's finish what we began on the parser" -> RESUME"""


def _ask(context, text):
    body = {"model": MODEL, "temperature": 0.3, "max_tokens": 1500,
            "chat_template_kwargs": {"enable_thinking": True},
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": f"{context}\nMessage: {text[:2000]}"}]}
    request = urllib.request.Request(f"{MODEL_URL}/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        content = json.load(response)["choices"][0]["message"]["content"] or ""
    found = LABELS.search(content.split("</think>")[-1])
    return found.group(0) if found else "CHAT"


async def read(context, text):
    """One label. If the model can't be asked, the message just goes through."""
    try:
        return await asyncio.to_thread(_ask, context, text)
    except Exception:
        log.warning("could not read intent", exc_info=True)
        return "CHAT"
