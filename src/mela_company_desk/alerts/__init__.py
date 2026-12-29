"""What the checks found, for people: `desktop` for the app on their computer, which notifies them,
and `run` for the chat channels of a company that wants it there, once a night.

No model is involved. What was sent is read from the audit, so nothing else keeps a state.
"""

from .desktop import events, to_check
from .run import Busy, Message, Report, run

__all__ = ["Busy", "Message", "Report", "events", "run", "to_check"]
