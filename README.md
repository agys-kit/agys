<img src="docs/logo.svg" alt="" width="72" align="right">

# agys

Lets a chat hand work to other agents and get back what really happened. A chat (the caller) starts an
agent in a role; the tool runs it as a separate process, records the call, and reports facts it observed itself: exit code, duration, commits, files
left uncommitted, tokens used.

It knows nothing about any particular project or kind of work. Roles are names you choose: a project
describes them in `agents.toml`. Ready-made sets of roles are available as presets (see below).

## Install

Python 3.11 or newer, no dependencies. In the project that should use it:

```
pip install git+https://github.com/agys-kit/agys     # into the project's virtual environment
agys init   # writes agents.toml with one neutral role, `worker`
```

To work on the tool itself, clone it and install the clone with `pip install -e <path>`.

Then name your roles and set the command of each in `agents.toml`, keep the log folder (`results/agents`) out of git,
and run `agys ping` to check that every role starts.

## Use

```
agys call worker task.md              # wait for the agent and print its answer and the facts
agys call worker task.md --detach     # run in the background; the chat is told when it ends
agys call worker q.md --kind review   # --kind is a word for what the call is
agys status                           # what runs, today's use, copies left behind
agys result [ID]                      # outcome of a background call, or its latest lines
agys stop [ID]                        # stop a running call
agys discard ID                       # remove the copy and branch a failed call left behind
agys roles                            # how each role is set up
```

The request is a text file (`-` reads standard input). Exit code: 0 done, 2 not started, 3 the agent
failed, timed out, was stopped, or its work did not land.

## What a role is

Each role in `agents.toml` has a command (with `{request}` for the request text, or `{request_file}` for
the path of a file holding it when requests can be longer than about 100 kB), optionally a file the agent is told to read first, and a way
of working:

| `copy` | The agent works in | Afterwards |
|---|---|---|
| `branch` | its own copy of the repository (a git worktree) on its own branch | clean work is merged into the main folder and the copy removed; otherwise the copy and branch are kept |
| `snapshot` | its own copy at the current commit | the copy is removed |
| `none` | the main folder | nothing |

So several agents can run at once without disturbing each other or the caller. A started agent cannot
start agents itself.

## Presets

`agys init --preset NAME` writes a set of roles for one kind of work, with a role file for each,
instead of the neutral start. They are examples to edit, not part of how the tool works.

- `code`: for software work in a git repository. A `builder` that works on its own branch and is merged
  when clean, a `reviewer` that reads a snapshot and whose answers are saved, and a role file for the
  `orchestrator` chat that directs them.

## Calls belong to a chat

Every call records the chat that started it, and the message at the end of a background call goes to
that chat. The chat is taken from `--chat`, else from `AGYS_CHAT`, else from `AGENT_SESSION_ID`,
which goose sets for commands a chat runs. When none is set (for example when the caller is not a
goose-native chat), the call is recorded without a chat; pass `--chat` in that case.

The message is one line posted to `NOTIFY_URL` (see `.env.example`) with the chat's id, the call's id
and `agentsRunning`: how many calls of that chat still run, so the receiver knows when the last one ended.

## Limits

- **Time:** `timeout` per role; the agent is stopped when it is reached.
- **Output:** `max_output_kb` per role; an agent whose model has written more text than that is stopped.
  This catches a model that repeats itself. What tools return to the model does not count.
- **At once:** `max_running` per role, and under `[limits]` `max_running` for the project and
  `max_running_per_chat` for one chat. A call beyond a limit is refused.
- **Per day:** `tokens_per_day` and `cost_per_day` under `[limits]`. Once the calls that ended today
  have used that much, new calls are refused.
- **Per call:** `max_tokens` and `max_cost` per role are reported at the end of a call that exceeded
  them. Agents report their use only when they end, so a call cannot be stopped for this while it runs.

## Records

In the project's log folder: `calls.jsonl` (a start line and an end line per call), `<call>.md` (the
transcript, written while the call runs), `<call>.result.md` (the outcome of a background call) and
`copies/` (the work copies). Other programs can read `calls.jsonl` to show what is running: a call is
running when it has a start line, no end line, and the process in `pid` is alive. `space` names the list of
processes that number belongs to; from another one, `<call>.lock` is locked as long as the call runs, and creating
`<call>.stop` stops it.

## Tests

`python -m unittest discover tests` runs the checks against a fake agent in a throwaway repository.

## About

agys (say "AG-is", from "agent system") is a personal tool, shared as it is. MIT licence, see `LICENSE`.
