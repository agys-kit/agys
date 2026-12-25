"""The list of calls: two JSON lines per call in calls.jsonl, one at the start and one at the end."""
import json
import os


def record(settings, entry):
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    with settings.calls_file.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def read_calls(settings):
    if not settings.calls_file.exists():
        return []
    return [json.loads(line) for line in settings.calls_file.read_text().splitlines() if line.strip()]


def finished_calls(settings):
    return [c for c in read_calls(settings) if c["event"] == "end"]


def call_records(settings, call_id):
    """Every record of one call, in the order they were written."""
    return [c for c in read_calls(settings) if c["id"] == call_id]


def started(settings, call_id):
    """Whether the agent of this call was started: there is a start record for it."""
    return any(c["event"] == "start" for c in call_records(settings, call_id))


def ended(settings, call_id):
    """Whether the call has an end record. A call whose agent ran should have one, whatever happened afterwards."""
    return any(c["event"] == "end" for c in call_records(settings, call_id))


def record_not_started(settings, call, why):
    """Record a call whose agent never ran: `call` holds the fields of an end record, `exit` is None and
    `not_started` says why. Nothing is written when the call has a start record (its agent ran, so it has an
    end record whatever happened after). Returns whether a record was written."""
    if started(settings, call["id"]):
        return False
    record(settings, {**call, "event": "end", "exit": None, "not_started": why})
    return True


def alive(pid):
    """Does this process still run? One that has ended but was not collected by its parent does not count."""
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True  # no /proc on this system: the signal test above is all there is


def open_calls(settings):
    """Calls with a start and no end. `running` says whether the process that runs the call still exists."""
    calls = read_calls(settings)
    ended = {c["id"] for c in calls if c["event"] == "end"}
    return [{**c, "running": alive(c.get("pid"))} for c in calls if c["event"] == "start" and c["id"] not in ended]
