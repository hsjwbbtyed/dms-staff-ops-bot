from __future__ import annotations

from dataclasses import dataclass

DONE, NOOP, DRY = "done", "noop", "dry"                # success-like
INVALID, NOTFOUND, DENIED = "invalid", "notfound", "denied"   # requester can fix; owner not bothered
ESCALATE = "escalate"                                  # anomaly -> DM the owner
CONFIRM = "confirm"                                    # needs a confirmation card


@dataclass(frozen=True)
class Outcome:
    kind: str
    text: str                 # shown to the requester
    owner_note: str = ""      # extra detail for the owner when kind == ESCALATE


@dataclass(frozen=True)
class Ctx:
    """Who asked, where. Passed to every feature for audit and replies."""
    requester: str     # Lark open_id
    chat_id: str
    message_id: str
