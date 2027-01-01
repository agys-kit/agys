"""Run one call to another agent and record what happened."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .settings import CALL_ENV, CHAT_ENV
from .records import began, hold, record, space


def git(settings, *args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd or settings.root, capture_output=True, text=True).stdout.strip()


def uncommitted(settings, cwd=None):
    return [l for l in git(settings, "status", "--porcelain", cwd=cwd).splitlines() if l.strip()]


GRACE = 5  # seconds an agent gets to end after SIGTERM, before it is sent SIGKILL


def new_call_id(role, kind):
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{role}-{kind}"


def tool_lines(message):
    """Readable lines for the tool calls and tool results in one JSON message of the agent's output."""
    out = []
    for part in message.get("content", []):
        kind = part.get("type")
        if kind == "toolRequest":
            call = (part.get("toolCall") or {}).get("value") or {}
            args = json.dumps(call.get("arguments") or {})
            out.append(f"\n> tool: {call.get('name', '?')} {args if args != '{}' else ''}".rstrip() + "\n")
        elif kind == "toolResponse":
            result = (part.get("toolResult") or {}).get("value") or {}
            content = result.get("content", []) if isinstance(result, dict) else []   # anything else: shown as empty
            text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
            if len(text) > 4000:
                text = text[:2000] + f"\n… ({len(text) - 4000} characters left out) …\n" + text[-2000:]
            out.append("\n".join("> " + l for l in text.splitlines()) + "\n")
    return out


def watch_stop(file, lock):
    """Ends this process as SIGTERM would once the file is there: how a chat in another list of processes stops a call."""
    while not lock.closed:
        if file.exists():
            file.unlink(missing_ok=True)
            os.kill(os.getpid(), signal.SIGTERM)
            return
        time.sleep(1)


def let_go(settings, call_id, lock):
    """After the end record: nobody needs to see or stop this call any more."""
    if lock:
        for end in ("lock", "stop"):
            (settings.log_dir / f"{call_id}.{end}").unlink(missing_ok=True)
        lock.close()


def run_call(settings, role, kind, request, timeout, call_id=None, cwd=None, extra_env=None, chat=None, max_output_kb=0, label=None):
    """Start the agent for `role` with `request` and wait for it. Returns (answer, facts).

    The transcript is written while the call runs. Output lines that are JSON messages
    (`{"type": "message", ...}`) are read as a transcript and the last assistant text is the answer;
    any other output is taken as it is. `facts` is what this code observed, not what the agent said:
    exit code, duration, commits made, files left uncommitted, whether it was stopped.
    The call ends at `timeout` seconds (the agent gets SIGTERM, then SIGKILL `GRACE` seconds later) or when this process gets SIGTERM (see `stop_call`). When reading the
    agent's output fails in any other way, the agent is stopped and the end record is written anyway (with the
    error in it) before the error is raised, so a started agent never keeps running with a start record only. The same
    holds when git fails while the head, the commits or the uncommitted files are read after the agent ended. An agent
    that closes its output and then exits on its own is not signalled: it is waited for, and its exit code is recorded.
    `cwd` is the folder the agent works in (default: the project root), for example a copy made with
    `copies.make_copy`; commits and uncommitted files are then read there. `extra_env` is added to its environment.
    `chat` is the chat the call belongs to; it is written into both records. With `max_output_kb`, an agent whose
    model has written more text than that is stopped (a model repeating itself would otherwise run to its time
    limit). Text counts, and plain output lines; what tools returned to the model does not.
    `label` is recorded as the call's request in place of the full text (the caller's own words, without the
    introduction every request of the role starts with).
    """
    if settings.called_as():
        raise PermissionError(f"this is a {settings.called_as()} call; an agent started here cannot start agents")
    template = settings.command_for(role)
    call_id = call_id or new_call_id(role, kind)
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    request_file = settings.log_dir / f"{call_id}.request.txt"
    if any("{request_file}" in a for a in template):   # a long request is handed over as a file
        request_file.write_text(request)
    args = [a.replace("{request}", request).replace("{request_file}", str(request_file)) for a in template]
    log_path = settings.log_dir / f"{call_id}.md"
    transcript = str(log_path.relative_to(settings.root))
    cwd = Path(cwd) if cwd else settings.root
    head_before, dirty_before = git(settings, "rev-parse", "HEAD", cwd=cwd), uncommitted(settings, cwd)
    started = time.strftime("%Y-%m-%dT%H:%M:%S")

    answer, plain, model, tokens, cost, written, t0 = "", [], None, None, None, 0, time.time()
    why = {"stopped": False, "timed_out": False, "over_output": False}
    proc, error, lock = None, None, None
    with log_path.open("w") as log:
        log.write(f"# {role}, {kind}, {started}\n\n## Request\n\n{request}\n\n## Transcript\n")
        log.flush()
        try:
            proc = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    errors="replace", start_new_session=True,
                                    env={**os.environ, **(extra_env or {}), settings.role_env: role, CALL_ENV: call_id, CHAT_ENV: chat or ""})
            lock = hold(settings, call_id)
            record(settings, dict(id=call_id, event="start", space=space(), role=role, kind=kind, t=started, head=head_before[:7],
                                  request=(label or request).strip()[:400], transcript=transcript, pid=os.getpid(), began=began(os.getpid()), agent_pid=proc.pid, agent_began=began(proc.pid),
                                  cwd=str(cwd.relative_to(settings.root)) if cwd != settings.root else ".", chat=chat))
            print(f"[agys] {role} started ({kind}); transcript: {transcript}", file=sys.stderr, flush=True)

            def end_it(reason):
                def handler(*_):
                    why[reason] = True
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                return handler
            signal.signal(signal.SIGALRM, end_it("timed_out"))
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):  # every way of ending this process ends the agent too
                signal.signal(sig, end_it("stopped"))
            signal.alarm(timeout)
            threading.Thread(target=watch_stop, args=(settings.log_dir / f"{call_id}.stop", lock), daemon=True).start()

            said = []  # text arrives in pieces; one answer is the pieces between two tool calls

            def flush():
                nonlocal answer
                text = "".join(said).strip()
                said.clear()
                if text:
                    answer = text
                    log.write(f"\n**{role}:** {text}\n")

            # Output that is not UTF-8 is read with a replacement sign, so that reading cannot fail on it.
            for line in proc.stdout:
                if max_output_kb and written > max_output_kb * 1024 and not why["over_output"]:
                    end_it("over_output")()
                try:
                    item = json.loads(line) if line.lstrip().startswith("{") else None
                except ValueError:
                    item = None
                if isinstance(item, dict) and item.get("type") == "message":
                    message = item.get("message", {})
                    texts = [p.get("text", "") for p in message.get("content", []) if p.get("type") == "text"]
                    if message.get("role") == "assistant" and texts:
                        said.extend(texts)
                        written += sum(len(t) for t in texts)   # what the model wrote, not what its tools returned
                        model = ((message.get("metadata") or {}).get("inference") or {}).get("requestedModel") or model
                    tools = tool_lines(message)
                    if tools:
                        flush()
                        log.writelines(tools)
                elif isinstance(item, dict) and item.get("type") == "complete":
                    tokens, cost = item.get("total_tokens"), item.get("cost_usd")
                elif line.strip():
                    written += len(line)
                    plain.append(line)
                    log.write(line)
                log.flush()
            flush()
        except BaseException as e:  # the agent must not keep running because reading its output failed
            error = e
            print(f"[agys] {type(e).__name__} while the agent ran: {e}", file=sys.stderr, flush=True)
        finally:
            # Whatever happened above, the agent is ended (or allowed to end on its own) and the call gets its end record.
            # Reading the agent's output ends when the agent closes it, not when the agent exits: an agent that still
            # works after its last line is not signalled, it is waited for, under the time limit, so that its own exit
            # code is the one recorded. Only after an error, a time-out or a stop is the agent sent SIGTERM, then
            # SIGKILL `GRACE` seconds later if it is still there (the alarm is off by then).
            if error is not None and proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            code = None
            while proc is not None and code is None:
                urgent = error is not None or why["timed_out"] or why["stopped"] or why["over_output"]   # the group got SIGTERM (above, or from the alarm)
                try:
                    code = proc.wait(timeout=GRACE if urgent else 1)
                except subprocess.TimeoutExpired:
                    if not urgent:
                        continue                   # still working after its last line; the time limit is still armed
                    try:                          # it ignores SIGTERM
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    code = proc.wait()
            signal.alarm(0)
            seconds = round(time.time() - t0)
            if not answer:
                answer = "".join(plain).strip()
            note = (", stopped at the time limit" if why["timed_out"] else ", stopped at the output limit" if why["over_output"]
                    else ", stopped on request" if why["stopped"] else "")
            log.write(f"\n## End\n\nexit code {code}, {seconds} s{note}\n")
            if proc is not None and error is not None:  # the commits are not read after an error: the record says so
                                                     # (no process: the agent never ran, and the caller records that)
                record(settings, dict(facts_of(call_id, role, kind, seconds, code, why, None, head_before, [], [], model, tokens, transcript, chat, cost),
                                      error=f"{type(error).__name__}: {error}"))
                let_go(settings, call_id, lock)
    if error is not None:
        raise error
    try:
        head_after = git(settings, "rev-parse", "HEAD", cwd=cwd)
        commits = git(settings, "log", "--format=%h %s", f"{head_before}..{head_after}", cwd=cwd).splitlines() if head_after != head_before else []
        dirty_after = [l for l in uncommitted(settings, cwd) if l not in dirty_before]
    except Exception as e:  # git failed after the agent ended: the call still gets its end record, with the error
        record(settings, dict(facts_of(call_id, role, kind, seconds, code, why, None, head_before, [], [], model, tokens, transcript, chat, cost),
                              error=f"{type(e).__name__}: {e}"))
        let_go(settings, call_id, lock)
        raise
    facts = facts_of(call_id, role, kind, seconds, code, why, head_after, head_before, commits, dirty_after, model, tokens, transcript, chat, cost)
    record(settings, facts)
    let_go(settings, call_id, lock)
    return answer, facts


def facts_of(call_id, role, kind, seconds, code, why, head, head_before, commits, uncommitted, model, tokens, transcript, chat=None, cost=None):
    """The end record of a call, or the `facts` returned with the answer (the same fields)."""
    return dict(id=call_id, event="end", role=role, kind=kind, t=time.strftime("%Y-%m-%dT%H:%M:%S"), seconds=seconds,
                exit=code, timed_out=why["timed_out"], stopped=why["stopped"], over_output=why.get("over_output", False), head=head[:7] if head else None,
                head_before=head_before[:7] if head_before else None, commits=commits, uncommitted=uncommitted,
                model=model, tokens=tokens, cost=cost, transcript=transcript, chat=chat)
