"""What may run: how many calls at once, and how much a project's agents may use in a day."""
import time

from .records import open_calls, read_calls


def running_calls(settings):
    return [c for c in open_calls(settings) if c["running"]]


def used_today(settings):
    """Tokens and cost of the calls that ended today, as their agents reported them."""
    today = time.strftime("%Y-%m-%d")
    ended = [c for c in read_calls(settings) if c["event"] == "end" and str(c.get("t", "")).startswith(today)]
    return sum(c.get("tokens") or 0 for c in ended), sum(c.get("cost") or 0 for c in ended)


def why_not(settings, role, chat=None):
    """Why a call of this role may not start now, or None when it may."""
    running = running_calls(settings)
    limits, r = settings.limits, settings.role(role)
    same_role = [c for c in running if c["role"] == role]
    if len(same_role) >= r.max_running:
        return (f"the {role} call {same_role[0]['id']} is still running, and only {r.max_running} {role} may run at a time. "
                "Wait for it, or stop it with `stop`.")
    if limits.get("max_running") and len(running) >= limits["max_running"]:
        return f"{len(running)} calls are running, and only {limits['max_running']} may run at a time in this project."
    mine = [c for c in running if chat and c.get("chat") == chat]
    if limits.get("max_running_per_chat") and len(mine) >= limits["max_running_per_chat"]:
        return f"this chat has {len(mine)} calls running, and a chat may have only {limits['max_running_per_chat']}."
    tokens, cost = used_today(settings)
    if limits.get("tokens_per_day") and tokens >= limits["tokens_per_day"]:
        return f"today's calls have used {tokens:,} tokens, and the limit for a day is {limits['tokens_per_day']:,}."
    if limits.get("cost_per_day") and cost >= limits["cost_per_day"]:
        return f"today's calls have cost {cost:.2f}, and the limit for a day is {limits['cost_per_day']:.2f}."
    return None


def over(role, facts):
    """What a finished call used beyond its role's limits, as text, or ''. It cannot be stopped for this
    while it runs, because agents report their use only at the end."""
    notes = []
    if role.max_tokens and (facts.get("tokens") or 0) > role.max_tokens:
        notes.append(f"{facts['tokens']:,} tokens, limit {role.max_tokens:,}")
    if role.max_cost and (facts.get("cost") or 0) > role.max_cost:
        notes.append(f"cost {facts['cost']:.2f}, limit {role.max_cost:.2f}")
    return "; ".join(notes)
