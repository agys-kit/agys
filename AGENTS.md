# goose-agents

## What this is

A command-line tool and small Python library with which a chat starts other agents (builder, reviewer,
any role), records each call and reports what the repository shows afterwards. It is installed into the
projects that use it and must stay independent of all of them. "Done" means a project can adopt it with
`goose-agents init`, a config file and no code of its own.

## Layout

- `src/goose_agents/settings.py`: the project's `agents.toml` (roles, limits, shared paths) and per-machine values from `.env`; which chat a call belongs to.
- `src/goose_agents/runner.py`: runs one call: starts the process, writes the transcript, stops it at the time or output limit, writes the start and end records.
- `src/goose_agents/records.py`: `calls.jsonl`. `limits.py`: what may start. `copies.py`: git worktrees and landing. `detach.py`: background calls and stopping. `notify.py`: the message to the chat.
- `src/goose_agents/cli.py`: the command `goose-agents`.
- `src/goose_agents/templates/`: what `init` writes: a neutral `agents.toml` with one role, and under `presets/<name>/` ready-made sets of roles with their role files (`code`: builder, reviewer, orchestrator).
- `tests/`: `test_cli.py` drives the command against `fake_agent.py`.

All paths in this file are relative to the repository root.

## Setup

1. Python 3.11+, standard library only. Nothing to install for development.
2. Run the tests with `python -m unittest discover tests` (about 25 s; they start real processes).
3. Try it by hand with `PYTHONPATH=src python -m goose_agents --help` in a project that has `agents.toml`.

## Conventions

- Standard library only. No dependency on any project that uses the tool: nothing project-specific in `src/`.
- No role names in the code. Roles exist only in a project's `agents.toml`; anything tied to one kind of work goes into a preset.
- The format of `calls.jsonl` is read by other programs. Add fields; do not rename or remove `id`, `event`, `role`, `kind`, `t`, `request`, `pid`, `transcript`, `chat`.
- Every change to starting, stopping, landing or limits needs a check in `tests/test_cli.py`.
- Never print or log the contents of a project's `.env`.
- Short imperative commit messages.

## How it behaves (checked)

- An agent's output is read as JSON lines of goose's `stream-json` format when it has them (`message` items give the answer and the model, the `complete` item gives `total_tokens` and `cost_usd`); any other output is taken as plain text.
- Tokens and cost arrive only in the last line, so per-call token limits can only be reported, not enforced while the call runs. The output limit is enforced while it runs.
- goose 1.64.0 sets `AGENT_SESSION_ID` to the chat's id for shell commands of a goose-native chat (checked with an e-INFRA model). It is not set for commands run by Claude Code through goose; such callers pass `--chat`.
- A started agent gets `GOOSE_AGENTS_ROLE`, `GOOSE_AGENTS_CALL` and `GOOSE_AGENTS_CHAT` (the caller's chat) in its environment; with `GOOSE_AGENTS_ROLE` set, `call` and `ping` refuse to run.
- `call --detach` returns only when the call has a start record or was refused (at most 20 s), so calls started in a row count each other against the limits, and a refusal is the command's own exit code 2, without a message to the chat.
- The output limit counts the model's text and plain output lines. goose's `stream-json` also carries what tools returned (a 60,000-character file read costs about 200 kB of output); counting that stopped healthy agents in the first real use.
- `result` read in the first moment after a call ended can show a result file that is not complete yet.

## Do not touch

- Never commit `.env`, credentials or large data files.

## Status

- **Last updated:** 2026-12-25
- **Done:** roles from `agents.toml`, calls with work copies and landing, background calls with a message to the caller's chat, calls recorded per chat, limits (time, output, at once per role, project and chat, tokens and cost per day, per-call use reported), `init`, `ping`, `status`, `result`, `stop`, `discard`. `init` presets. Checked with 20 tests against a fake agent, and once end to end with real goose agents and a chat receiving the message.
- **Next:** adopt it in a first project; a way for chats that are not goose-native to learn their own id; stop a call from outside the command line.
- **Open questions:** none.
