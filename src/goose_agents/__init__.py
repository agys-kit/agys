"""Start other agents as separate processes, record every call, and tell the caller's chat when one ends.

Nothing here knows about a particular project. A project describes its roles and limits in
`agents.toml` (see `settings.py`) and uses the command `goose-agents` (see `cli.py`), or the functions:

    settings = Settings.load(root)
    answer, facts = run_call(settings, "builder", "task", request_text, timeout=3600, chat=settings.caller_chat())

- `settings.py`: the project's description: roles, limits, where the records go; per-machine values from `.env`.
- `runner.py`: runs one call: starts the process, writes the transcript while it runs, stops it at the
  time or output limit or on request, and returns the answer with the facts the repository shows.
- `records.py`: the list of calls (`calls.jsonl`): start and end of each, calls without an end.
- `limits.py`: how many calls may run at once (per role, per project, per chat) and the use allowed per day.
- `detach.py`: runs a call as a process of its own, so the caller does not wait; `stop` ends it.
- `notify.py`: one-line message to the caller's chat when a detached call has ended.
- `copies.py`: a copy of the repository per call (git worktree), so several agents can work at once;
  landing a copy's commits in the main folder.
- `cli.py`: the command line on top of these.

Only the Python standard library is used.
"""
from .settings import Settings, Role, find_root
from .runner import run_call
from .records import read_calls, open_calls, finished_calls, started, ended, record_not_started
from .detach import start_detached, stop_call
from .notify import notify
from .copies import make_copy, remove_copy, land, list_copies
from .limits import why_not, used_today, running_calls

__all__ = ["Settings", "Role", "find_root", "run_call", "read_calls", "open_calls", "finished_calls", "started", "ended",
           "record_not_started", "start_detached", "stop_call", "notify", "make_copy", "remove_copy", "land", "list_copies",
           "why_not", "used_today", "running_calls"]
