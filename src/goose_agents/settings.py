"""A project's description of its agents: where the records go, the roles, and the limits.

The description is `agents.toml` in the project's root (committed). What differs between machines,
such as the command that starts a role or where messages to the chat are sent, comes from the
environment or the project's `.env` (not committed) and wins over the file.
"""
import os
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG = "agents.toml"
ROLE_ENV = "GOOSE_AGENTS_ROLE"   # set for a started agent, so it cannot start agents itself
CHAT_ENV = "GOOSE_AGENTS_CHAT"   # the chat a call belongs to, when the caller names it
CALL_ENV = "GOOSE_AGENTS_CALL"   # the id of the call an agent was started for
SESSION_ENV = "AGENT_SESSION_ID"  # goose sets this for commands that a chat runs
COPY_MODES = ("branch", "snapshot", "none")


def read_env_file(path):
    """KEY=value lines of a .env file. Only this module reads the file, and it never prints it."""
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def find_root(start=None):
    """The nearest folder at or above `start` that holds agents.toml, or None."""
    here = Path(start or os.getcwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG).is_file():
            return folder
    return None


@dataclass
class Role:
    name: str
    command: str = ""          # command line with {request} or {request_file}; <NAME>_CMD in the environment or .env wins
    instructions: str = ""     # file the agent is told to read first, relative to the root
    copy: str = "none"         # branch: own copy and branch, landed when clean; snapshot: own copy, removed; none: the main folder
    timeout: int = 3600        # seconds
    max_running: int = 1       # calls of this role at the same time
    max_output_kb: int = 0     # the agent is stopped when it has written more than this (0: no limit)
    max_tokens: int = 0        # reported as exceeded at the end of a call (0: no limit)
    max_cost: float = 0.0      # likewise, in the currency the agent reports
    save: str = ""             # folder in which each answer is saved as a file, relative to the root
    env: dict = field(default_factory=dict)  # added to the agent's environment; {copy} is the folder it works in


@dataclass
class Settings:
    root: Path                 # the repository the agents work in
    log_dir: Path              # transcripts, results and calls.jsonl
    roles: dict = field(default_factory=dict)
    share: list = field(default_factory=list)   # untracked paths linked into every copy
    limits: dict = field(default_factory=dict)  # max_running, max_running_per_chat, tokens_per_day, cost_per_day
    preamble: str = ""         # how a request is introduced; {role}, {instructions}, {request}
    env: dict = field(default_factory=dict, repr=False)
    role_env: str = ROLE_ENV

    @classmethod
    def load(cls, root):
        root = Path(root).resolve()
        file = root / CONFIG
        data = tomllib.loads(file.read_text()) if file.is_file() else {}
        env = {**read_env_file(root / ".env"), **os.environ}  # the environment wins over .env
        roles = {}
        for name, values in (data.get("roles") or {}).items():
            known = {k: v for k, v in values.items() if k in Role.__dataclass_fields__ and k != "name"}
            unknown = sorted(set(values) - set(known))
            if unknown:
                raise ValueError(f"{CONFIG}: unknown setting for the role {name}: {', '.join(unknown)}")
            role = Role(name=name, **known)
            if role.copy not in COPY_MODES:
                raise ValueError(f"{CONFIG}: copy of the role {name} must be one of {', '.join(COPY_MODES)}")
            roles[name] = role
        return cls(root=root, log_dir=root / data.get("log_dir", "results/agents"), roles=roles,
                   share=list(data.get("share") or []), limits=dict(data.get("limits") or {}),
                   preamble=data.get("preamble", ""), env=env)

    @property
    def calls_file(self):
        return self.log_dir / "calls.jsonl"

    def get(self, key, default=""):
        return self.env.get(key) or default

    def role(self, name):
        if name not in self.roles:
            raise LookupError(f"there is no role {name!r} in {CONFIG}" + (f" (roles: {', '.join(self.roles)})" if self.roles else ""))
        return self.roles[name]

    def command_for(self, role):
        """The command line that starts a role. `{request}` stands for the request text, `{request_file}` for
        the path of a file holding it (for requests too long for a command line, about 100 kB)."""
        key = f"{role.upper().replace('-', '_')}_CMD"
        value = self.get(key) or (self.roles[role].command if role in self.roles else "")
        if not value:
            raise LookupError(f"no command for the role {role}. Set `command` in {CONFIG} or {key} in .env.")
        args = shlex.split(value)
        if not any("{request}" in a or "{request_file}" in a for a in args):
            raise LookupError(f"the command for the role {role} must contain {{request}} or {{request_file}}.")
        return args

    def called_as(self):
        """The role of the agent running this code, if it was started through this tool."""
        return os.environ.get(self.role_env, "")

    def caller_chat(self, named=None):
        """The chat a call belongs to: the one named, else GOOSE_AGENTS_CHAT, else the chat goose says this command runs in."""
        return named or os.environ.get(CHAT_ENV) or os.environ.get(SESSION_ENV) or None
