"""The TUI of mrouteagent as its own package: a client of the running service.

One TUI run is one chat session: the transcript scrolls above, the editor and
the status bar sit fixed below. This process holds no state of its own: it is
a client of the running service and reads the same /api the panel reads (see
ADR 0002). Model selection, failover, escalation and compaction stay in the
service; the TUI only shows what the event stream tells it, and every message
it sends is a chat turn of the same session the panel would show.
"""

__version__ = "0.1.0"
