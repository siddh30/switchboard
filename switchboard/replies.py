"""What the valve hands back to whoever is showing it to you."""

from dataclasses import dataclass

BOT = "switchboard"


@dataclass
class Reply:
    speaker: str  # a harness name, or BOT for the valve's own notices
    text: str
    suggestion: tuple | None = None  # (harness, task) that the user may approve
    then: str | None = None  # send this to the newly opened harness straight away
    ack: bool = False  # only says a message was taken in; a reaction is enough
    route_back: str | None = None  # something to look for via Hermes, if the user agrees
    tasks: list | None = None  # (number, title) choices to pick back up
    original: str | None = None  # the message to send if none of those is wanted
    stop_button: bool = False  # offer to cut the current step short
    urgent: bool = False  # the current step is being cut short


async def silent(_):
    pass
