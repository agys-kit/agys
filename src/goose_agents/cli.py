"""The command `goose-agents`: start an agent in a role, record the call, and report what the repository shows.

  goose-agents init [--preset NAME] write a starting agents.toml into this folder; with a preset, a set of
                                    roles for a kind of work and their role files (code: builder, reviewer)
  goose-agents roles                the roles of this project and how each is set up
  goose-agents ping [ROLE ...]      test that the roles start; nothing is saved
  goose-agents call ROLE FILE       give the role one request; FILE holds the text, - reads stdin
  goose-agents status               running calls, today's use, copies left behind
  goose-agents result [ID]          the outcome of a call started with --detach (default: the newest);
                                    while it is still running, the end of its transcript
  goose-agents stop [ID]            stop a running call and record it as stopped
  goose-agents discard ID           remove the copy and the branch that a call left behind

`call` takes --detach: the call then runs as a process of its own and the command returns at once. When
the call ends, its outcome is in <log_dir>/<call>.result.md and a one-line message is sent to the chat
that started it (NOTIFY_URL in .env), so nobody has to wait or poll.

Each call belongs to a chat: the one given with --chat, else GOOSE_AGENTS_CHAT, else the chat goose
names for commands it runs (AGENT_SESSION_ID). Without any of these the call is recorded without a chat.

Exit code: 0 done, 2 not started, 3 the agent failed, timed out, was stopped, or its work did not land.
"""
import argparse
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

from . import limits
from .copies import land, list_copies, make_copy, remove_copy
from .detach import start_detached, stop_call
from .notify import notify
from .records import ended, open_calls, read_calls, record_not_started, started
from .runner import new_call_id, run_call
from .settings import CHAT_ENV, CONFIG, Settings, find_root

TEMPLATES = Path(__file__).parent / "templates"
PING = ("Connection test only, not a task. Do not read or change files. Reply with one line: READY, and nothing else.")
PING_TIMEOUT = 180
DETACH_WAIT = 20   # seconds `call --detach` waits to see whether the call started
BORN = time.time()


class NotStarted(SystemExit):
    """The command ends because the agent could not be started; `why` says why."""

    def __init__(self, why):
        super().__init__(2)
        self.why = why


def not_started(why):
    print(f"Not started: {why}", file=sys.stderr)
    raise NotStarted(why)


def load(args):
    root = Path(args.project).resolve() if args.project else find_root()
    if not root or not (root / CONFIG).is_file():
        print(f"No {CONFIG} found here or above. Run `goose-agents init` in the project's folder.", file=sys.stderr)
        raise SystemExit(2)
    try:
        return Settings.load(root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(2)


def rel(settings, path):
    try:
        return Path(path).resolve().relative_to(settings.root)
    except ValueError:
        return Path(path)


def how_it_ended(facts):
    if facts.get("timed_out"):
        return "STOPPED AT THE TIME LIMIT"
    if facts.get("over_output"):
        return "STOPPED AT THE OUTPUT LIMIT"
    if facts.get("stopped"):
        return "STOPPED ON REQUEST"
    if facts.get("not_started"):
        return f"COULD NOT BE STARTED ({facts['not_started']})"
    if facts.get("exit") is None:
        return "ENDED WITHOUT A RESULT"
    return "finished" if facts["exit"] == 0 else f"FAILED (exit code {facts['exit']})"


def ok(facts):
    return facts["exit"] == 0 and not facts["timed_out"] and not facts["stopped"] and not facts.get("over_output")


def used(facts):
    parts = [f"{facts['tokens']:,} tokens" if facts.get("tokens") else "", f"cost {facts['cost']:.4f}" if facts.get("cost") else ""]
    return ", ".join(p for p in parts if p)


def print_facts(facts, extra=()):
    print("\n---- recorded by goose-agents (not written by the agent) ----")
    print(f"call: {facts['id']}, {facts['seconds']} s, exit code {facts['exit']}, {how_it_ended(facts)}"
          + (f", model requested {facts['model']}" if facts.get("model") else "") + (f", {used(facts)}" if used(facts) else ""))
    print(f"chat: {facts.get('chat') or 'not known'}")
    print(f"transcript: {facts['transcript']}")
    print("commits made: " + ("none" if not facts["commits"] else ""))
    for c in facts["commits"]:
        print(f"  {c}")
    print("left uncommitted: " + ("nothing" if not facts["uncommitted"] else ", ".join(facts["uncommitted"])))
    for line in extra:
        print(line)


def with_role(settings, role, text):
    """The request as the agent gets it: who it is, what to read first, and the caller's text."""
    if settings.preamble:
        return settings.preamble.format(role=role.name, instructions=role.instructions, request=text.strip())
    read = f"Read {role.instructions} first and follow that file exactly. " if role.instructions else ""
    return f"You are the {role.name} of this repository. {read}The caller sent you this request:\n\n{text.strip()}\n"


def read_request(path):
    text = sys.stdin.read() if path == "-" else Path(path).read_text()
    if not text.strip():
        not_started("the request is empty.")
    return text


def check_may_start(settings, role, chat):
    if settings.called_as():
        not_started(f"this is a {settings.called_as()} call; an agent started here cannot start agents.")
    why = limits.why_not(settings, role, chat)
    if why:
        not_started(why)


def running_for(settings, chat, but=None):
    """How many calls of this chat still run (of the whole project when the chat is not known)."""
    return len([c for c in limits.running_calls(settings) if c["id"] != but and (not chat or c.get("chat") == chat)])


def tell(settings, args, chat, call_id, role, text):
    """After a detached call: one line to the chat that started it. Says on the result file whether it arrived."""
    if not args.detached_run:
        return
    delivered, detail = notify(settings, text, chat=chat, callId=call_id, role=role, agentsRunning=running_for(settings, chat, but=call_id))
    print(f"message to the chat: {'sent' if delivered else 'NOT SENT (' + detail + ')'}")


def detach(settings, args, role, kind, chat):
    """With --detach: start this same command as a process of its own and return True."""
    if not args.detach:
        return False
    call_id = new_call_id(role, kind)
    argv = [sys.executable, "-m", "goose_agents", "--project", str(settings.root), "call", role, args.file, "--kind", kind,
            "--call-id", call_id, "--detached-run"] + (["--timeout", str(args.timeout)] if args.timeout else []) + (["--chat", chat] if chat else [])
    if args.file == "-":  # the text cannot be read from stdin later: keep it next to the records
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        kept = settings.log_dir / f"{call_id}.request.md"
        kept.write_text(args.request_text)
        argv[argv.index("-")] = str(kept)
    result = start_detached(settings, argv, call_id)
    # Wait until the call has really started (or was refused), so that the caller hears the truth and
    # calls started one after another count each other against the limits.
    for _ in range(int(DETACH_WAIT / 0.1)):
        if started(settings, call_id) or ended(settings, call_id):
            break
        time.sleep(0.1)
    refused = next((c.get("not_started") for c in read_calls(settings) if c["id"] == call_id and c.get("not_started")), None)
    if refused:
        not_started(refused)
    print(f"Started in the background: {call_id}\nIts outcome will be in {result}; a message is sent to the chat when it ends "
          f"({'chat ' + chat if chat else 'chat not known'}).\nLook with `goose-agents result {call_id}`, stop with `goose-agents stop {call_id}`.")
    return True


def cmd_call(args):
    settings = load(args)
    try:
        role = settings.role(args.role)
    except LookupError as e:
        not_started(str(e))
    chat = settings.caller_chat(args.chat)
    kind = args.kind
    args.request_text = read_request(args.file) if not args.detached_run or args.file != "-" else ""
    if not args.detached_run:
        check_may_start(settings, role.name, chat)
        try:
            settings.command_for(role.name)
        except LookupError as e:
            not_started(str(e))
    if detach(settings, args, role.name, kind, chat):
        return 0
    call_id = args.call_id or new_call_id(role.name, kind)
    branch = f"call/{call_id}" if role.copy == "branch" else None
    copy = None
    try:
        check_may_start(settings, role.name, chat)
        if role.copy != "none":
            try:
                copy = make_copy(settings, call_id, branch=branch, share=settings.share)
            except RuntimeError as e:
                not_started(str(e))
        env = {k: str(v).replace("{copy}", str(copy or settings.root)) for k, v in role.env.items()}
        try:
            answer, facts = run_call(settings, role.name, kind, with_role(settings, role, args.request_text), args.timeout or role.timeout,
                                     call_id=call_id, cwd=copy, extra_env=env, chat=chat, max_output_kb=role.max_output_kb,
                                     label=args.request_text)
        except (LookupError, PermissionError) as e:
            raise NotStarted(str(e)) from e
    except (Exception, SystemExit) as e:
        failed(settings, args, role, kind, call_id, copy, branch, chat, e)
    print(answer)
    extra, landed = [], True
    if role.copy == "branch":
        # Land what the agent committed, if it finished cleanly. Otherwise its copy and branch stay for a look.
        if ok(facts) and not facts["uncommitted"]:
            landed, how = land(settings, branch) if facts["commits"] else (True, "nothing to land")
            if landed:
                remove_copy(settings, copy, branch)
            extra.append(f"landed in the main folder ({how})" if landed
                         else f"NOT LANDED: {how}. The commits are on branch {branch}; the copy is kept.")
        else:
            landed = False
            extra.append(f"NOT LANDED, because the call did not finish cleanly. Its commits are on branch {branch} and its copy is kept in "
                         f"{rel(settings, copy)}. Look at it, then land it by hand or remove it with `goose-agents discard {call_id}`.")
    elif role.copy == "snapshot":
        remove_copy(settings, copy)
    if role.save and ok(facts) and answer.strip():
        folder = settings.root / role.save
        folder.mkdir(parents=True, exist_ok=True)
        saved = folder / f"{time.strftime('%Y-%m-%d-%H%M')}-{role.name}-{kind}.md"
        saved.write_text(answer.rstrip() + "\n")
        extra.append(f"answer saved unchanged: {rel(settings, saved)}")
    beyond = limits.over(role, facts)
    if beyond:
        extra.append(f"OVER THE LIMIT of the role: {beyond}")
    print_facts(facts, extra)
    summary = (f"The {role.name} call {call_id} has ended: {how_it_ended(facts)}, {len(facts['commits'])} commits"
               + (", landed" if role.copy == "branch" and landed else ", NOT LANDED" if role.copy == "branch" else "")
               + (f", OVER THE LIMIT ({beyond})" if beyond else "") + f". Read {rel(settings, settings.log_dir)}/{call_id}.result.md")
    tell(settings, args, chat, call_id, role.name, summary)
    return 0 if ok(facts) and landed else 3


def failed(settings, args, role, kind, call_id, copy, branch, chat, e):
    """A call raised after its id was chosen. Either the agent ran: there is a start record, the runner wrote an
    end record, and a copy on a branch is kept because it may hold the agent's commits. Or it did not run: one
    record with `not_started` is written here and the copy and branch are removed. The chat is told which.
    Exit code 3 when the agent ran, 2 when it did not."""
    why = getattr(e, "why", None) or (f"{type(e).__name__}: {e}" if not isinstance(e, SystemExit) else str(e.code))
    if not isinstance(e, SystemExit):
        traceback.print_exc()
    ran = started(settings, call_id)
    keep = ran and branch and copy is not None
    if copy is not None and not keep:
        remove_copy(settings, copy, branch)
    where = f"{rel(settings, settings.log_dir)}/{call_id}.result.md"
    if not ran:
        record_not_started(settings, dict(id=call_id, role=role.name, kind=kind, t=time.strftime("%Y-%m-%dT%H:%M:%S"), seconds=None,
                                          timed_out=False, stopped=False, head=None, head_before=None, commits=[], uncommitted=[],
                                          model=None, tokens=None, cost=None, transcript=None, chat=chat), why)
        text = f"The {role.name} call {call_id} could not be started: {why}. The {role.name} did not run, and no copy was left. Read {where}"
    else:
        kept = f" Its copy and the branch {branch} are kept." if keep else ""
        text = f"The {role.name} call {call_id} ran but the command failed afterwards: {why}.{kept} Read {where}"
    print(text)
    if ran or time.time() - BORN > DETACH_WAIT:   # a call refused at once was reported by the command that started it
        tell(settings, args, chat, call_id, role.name, text)
    raise SystemExit(3 if ran else 2)


def cmd_ping(args):
    settings = load(args)
    bad, missing = 0, []
    for name in args.roles or list(settings.roles):
        try:
            settings.role(name)
            check_may_start(settings, name, None)
            answer, facts = run_call(settings, name, "ping", PING, PING_TIMEOUT)
        except (NotStarted, LookupError, PermissionError) as e:
            missing.append(name)
            print(f"{name}: NOT STARTED ({getattr(e, 'why', None) or e})")
            continue
        good = ok(facts) and "READY" in answer and not facts["commits"] and not facts["uncommitted"]
        bad += not good
        print(f"{name}: {'ok' if good else 'FAILED'} ({facts['seconds']} s), model requested: {facts['model'] or 'not reported'}"
              f"{', ' + used(facts) if used(facts) else ''}; it answered: {answer[-300:]!r}")
    return 2 if missing else (3 if bad else 0)


def cmd_roles(args):
    settings = load(args)
    for r in settings.roles.values():
        try:
            command = " ".join(settings.command_for(r.name)[:6]) + " …"
        except LookupError as e:
            command = f"NOT SET ({e})"
        print(f"{r.name}: copy {r.copy}, time limit {r.timeout} s, at most {r.max_running} at a time"
              + (f", output limit {r.max_output_kb} kB" if r.max_output_kb else "") + (f", reads {r.instructions}" if r.instructions else "")
              + (f", answers saved in {r.save}" if r.save else "") + f"\n  command: {command}")
    if not settings.roles:
        print(f"No roles in {CONFIG}.")
    return 0


def cmd_status(args):
    settings = load(args)
    chat = settings.caller_chat(args.chat)
    running = limits.running_calls(settings)
    print(f"this chat: {chat or 'not known'}")
    print("running calls: " + ("none" if not running else ""))
    for c in running:
        print(f"  {c['id']} ({c['role']}, started {c['t']}, chat {c.get('chat') or 'not known'}{', THIS CHAT' if chat and c.get('chat') == chat else ''})")
    lost = [c for c in open_calls(settings) if not c["running"]]
    for c in lost:
        print(f"  {c['id']}: its process is gone without an end record; close it with `goose-agents stop {c['id']}`")
    tokens, cost = limits.used_today(settings)
    lim = settings.limits
    print(f"used today by ended calls: {tokens:,} tokens" + (f" of {lim['tokens_per_day']:,}" if lim.get("tokens_per_day") else "")
          + f", cost {cost:.2f}" + (f" of {lim['cost_per_day']:.2f}" if lim.get("cost_per_day") else ""))
    ends = [c for c in read_calls(settings) if c["event"] == "end"][-5:]
    print("last calls: " + ("none" if not ends else ""))
    for c in ends:
        print(f"  {c['id']}: {how_it_ended(c)}, {c.get('seconds')} s, {len(c.get('commits') or [])} commits{', ' + used(c) if used(c) else ''}")
    copies = list_copies(settings)
    print("copies left behind: " + ("none" if not copies else ", ".join(p.name for p in copies)))
    return 0


def cmd_result(args):
    settings = load(args)
    calls = read_calls(settings)
    ids = [c["id"] for c in calls if c["event"] == "start"] + [p.name[:-len(".result.md")] for p in settings.log_dir.glob("*.result.md")]
    call_id = args.id or (sorted(set(ids))[-1] if ids else None)
    if not call_id:
        print("No calls yet.")
        return 0
    result, transcript = settings.log_dir / f"{call_id}.result.md", settings.log_dir / f"{call_id}.md"
    if ended(settings, call_id) or not started(settings, call_id):
        print(result.read_text() if result.exists() else f"No result file for {call_id} (it was not started with --detach); its transcript is {rel(settings, transcript)}.")
        return 0
    print(f"{call_id} is still running. The end of its transcript ({rel(settings, transcript)}):\n")
    print(transcript.read_text()[-3000:] if transcript.exists() else "(nothing written yet)")
    return 0


def cmd_stop(args):
    settings = load(args)
    done = stop_call(settings, args.id)
    print("\n".join(done) if done else "No running call" + (f" with the id {args.id}." if args.id else "."))
    return 0


def cmd_discard(args):
    settings = load(args)
    if any(c["id"] == args.id and c["running"] for c in open_calls(settings)):
        print(f"{args.id} is still running; stop it first.", file=sys.stderr)
        return 2
    path = settings.log_dir / "copies" / args.id
    remove_copy(settings, path, f"call/{args.id}")
    print(f"Removed the copy and the branch of {args.id} (what was only there is gone).")
    return 0


def presets():
    return sorted(p.name for p in (TEMPLATES / "presets").iterdir() if p.is_dir())


def cmd_init(args):
    """Write a starting agents.toml: one neutral role, or with --preset a set of roles for a kind of work
    together with their role files. Existing files are never overwritten."""
    root = Path(args.project or os.getcwd()).resolve()
    if args.preset and args.preset not in presets():
        print(f"There is no preset {args.preset!r}. Presets: {', '.join(presets())}", file=sys.stderr)
        return 2
    source = TEMPLATES / "presets" / args.preset if args.preset else TEMPLATES
    made = []
    for file, target in ((source / CONFIG, root / CONFIG), *((p, root / "docs" / "roles" / p.name) for p in sorted((source / "roles").glob("*.md")))):
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        made.append(str(target.relative_to(root)))
    print("Written: " + ", ".join(made) if made else "Nothing written: the files exist already.")
    print(f"Next: name your roles and set their commands in {CONFIG} (or <ROLE>_CMD in .env), keep the log folder out of git, "
          f"then run `goose-agents ping`." + ("" if args.preset else f" Ready-made sets of roles: `goose-agents init --preset NAME` ({', '.join(presets())})."))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="goose-agents", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", help="the project's folder (default: the nearest folder at or above this one with agents.toml)")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("init"); s.add_argument("--preset", help="a ready-made set of roles, for example: code"); s.set_defaults(run=cmd_init)
    sub.add_parser("roles").set_defaults(run=cmd_roles)
    s = sub.add_parser("ping"); s.add_argument("roles", nargs="*"); s.set_defaults(run=cmd_ping)
    s = sub.add_parser("call")
    s.add_argument("role"); s.add_argument("file")
    s.add_argument("--kind", default="task", help="a word for what the call is (task, review, advice); part of the call's id")
    s.add_argument("--detach", action="store_true", help="do not wait: run in the background and tell the chat when it ends")
    s.add_argument("--timeout", type=int, help="seconds; default: the role's time limit")
    s.add_argument("--chat", help="the chat this call belongs to (default: the one goose names)")
    s.add_argument("--call-id", help=argparse.SUPPRESS); s.add_argument("--detached-run", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(run=cmd_call)
    s = sub.add_parser("status"); s.add_argument("--chat"); s.set_defaults(run=cmd_status)
    s = sub.add_parser("result"); s.add_argument("id", nargs="?"); s.set_defaults(run=cmd_result)
    s = sub.add_parser("stop"); s.add_argument("id", nargs="?"); s.set_defaults(run=cmd_stop)
    s = sub.add_parser("discard"); s.add_argument("id"); s.set_defaults(run=cmd_discard)
    args = p.parse_args(argv)
    return args.run(args)
