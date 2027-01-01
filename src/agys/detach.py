"""Run a call as a process of its own, so that whoever started it does not have to wait, and stop one."""
import os
import signal
import subprocess
import time

from .records import began, near, open_calls, record, running


def start_detached(settings, argv, call_id):
    """Start `argv` (a command that will make the call with this id) detached from the caller.

    Its output goes to <log_dir>/<call_id>.result.md, which is the place to read the outcome.
    Returns that path relative to the project root.
    """
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    result = settings.log_dir / f"{call_id}.result.md"
    with result.open("w") as out:
        subprocess.Popen(argv, cwd=settings.root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True)
    return result.relative_to(settings.root)


def stop_call(settings, call_id=None, wait=20):
    """Stop a running call (the newest one without an end, or the one named). Returns a list of what was done."""
    done = []
    for call in open_calls(settings):
        if call_id and call["id"] != call_id:
            continue
        if call["running"]:
            if near(call):
                os.kill(call["pid"], signal.SIGTERM)  # the runner stops the agent and writes the end record
            else:  # it runs where this process cannot reach it, and looks for this file
                (settings.log_dir / f"{call['id']}.stop").touch()
            for _ in range(wait * 4):  # until the runner has written the end record, or is gone
                if not running(settings, call) or call["id"] not in {c["id"] for c in open_calls(settings)}:
                    break
                time.sleep(0.25)
        if call["id"] in {c["id"] for c in open_calls(settings)}:
            # The runner is gone without an end record (killed, or the machine restarted): close the record here.
            try:
                if near(call) and call.get("agent_began") in (None, began(call.get("agent_pid"))):  # else the number could be another program's
                    os.killpg(call.get("agent_pid") or -1, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, TypeError):
                pass
            record(settings, dict(id=call["id"], event="end", role=call["role"], kind=call["kind"],
                                  t=time.strftime("%Y-%m-%dT%H:%M:%S"), seconds=None, exit=None, timed_out=False, stopped=True,
                                  lost=True, head=call.get("head"), commits=[], uncommitted=[], model=None, tokens=None, chat=call.get("chat"),
                                  transcript=call["transcript"]))
            done.append(f"{call['id']}: the process was already gone; recorded as ended without a result")
        else:
            done.append(f"{call['id']}: stopped")
    return done
