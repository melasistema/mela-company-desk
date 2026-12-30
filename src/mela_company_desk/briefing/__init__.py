"""The weekly briefing: a fixed sequence and not an agent.

`facts` asks the tools, `actions` ranks what to do by rules, `template` writes the text. If the
company wants it, `summary` lets a model write it better, and checks each paragraph against the
figures it is about. `run` puts it together, keeps it and sends it, and `read` gives it to whoever
may use every tool it is made of.
"""

from .read import latest, read
from .run import Report, run

__all__ = ["Report", "latest", "read", "run"]
