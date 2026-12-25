"""A copy of the repository for one call, so that several agents can work at the same time.

A copy is a git worktree: its own folder and, for an agent that commits, its own branch, on the same
repository. An agent in a copy cannot disturb the main folder or another agent, and what it committed
is known exactly, whatever happens elsewhere meanwhile.
"""
import shutil
import subprocess
from pathlib import Path


def _git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def copies_dir(settings):
    return settings.log_dir / "copies"


def make_copy(settings, name, branch=None, share=()):
    """Make a copy of the repository at its current commit and return its folder.

    With `branch`, the copy is on a new branch of that name (for an agent that commits); without, it
    is a fixed snapshot (for an agent that only reads). `share` lists paths that git does not track but
    the agent needs (a virtual environment, settings, result folders): each becomes a link to the main
    folder's one, and is kept out of `git status` in every copy.
    """
    path = copies_dir(settings) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git(settings.root, "worktree", "add", *(["-b", branch] if branch else ["--detach"]), str(path), "HEAD")
    if code:
        raise RuntimeError(f"could not make a copy of the repository: {out}")
    if share:
        _, common = _git(settings.root, "rev-parse", "--git-common-dir")
        exclude = (settings.root / common).resolve() / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        have = exclude.read_text().splitlines() if exclude.exists() else []
        missing = [f"/{rel}" for rel in share if f"/{rel}" not in have]
        if missing:
            exclude.write_text("\n".join(have + missing) + "\n")
        for rel in share:
            source, link = settings.root / rel, path / rel
            if source.exists() and not link.exists():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(source)
    return path


def remove_copy(settings, path, branch=None):
    """Remove a copy's folder and, if named, its branch. What was not landed or committed elsewhere is lost."""
    _git(settings.root, "worktree", "remove", "--force", str(path))
    if Path(path).exists():
        shutil.rmtree(path, ignore_errors=True)
    _git(settings.root, "worktree", "prune")
    if branch:
        _git(settings.root, "branch", "-D", branch)


def land(settings, branch):
    """Bring a branch's commits into the main folder's branch. Returns (landed, detail); never leaves a half merge."""
    code, out = _git(settings.root, "merge", "--no-edit", branch)
    if code == 0:
        return True, "fast-forward" if "Fast-forward" in out else ("nothing new" if "Already up to date" in out else "merged")
    _git(settings.root, "merge", "--abort")
    return False, " ".join(out.split())[:300]


def list_copies(settings):
    """Folders of copies that still exist (left behind by calls that failed, were stopped or did not land)."""
    d = copies_dir(settings)
    return sorted(p for p in d.iterdir() if p.is_dir()) if d.exists() else []
