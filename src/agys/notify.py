"""Tell the caller's chat that something has happened, through a local endpoint that accepts such messages."""
import json
import urllib.error
import urllib.request


def notify(settings, text, chat=None, **fields):
    """POST one line of text to NOTIFY_URL. Returns (delivered, detail); never raises.

    The body is {"text", "dir"}, "sessionId" when the chat is known, the given fields (for example the
    call's id and how many of the chat's calls still run), and what NOTIFY_FIELDS holds (JSON; a way
    to address a chat whose id is not known). NOTIFY_TOKEN is sent in the header X-Nudge-Token.
    Without NOTIFY_URL nothing is sent.
    """
    url = settings.get("NOTIFY_URL")
    if not url:
        return False, "NOTIFY_URL is not set"
    try:
        extra = json.loads(settings.get("NOTIFY_FIELDS", "{}"))
        body = {"text": " ".join(text.split())[:500], "dir": str(settings.root), **extra, **fields}
        if chat:
            body["sessionId"] = chat
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Nudge-Token": settings.get("NOTIFY_TOKEN")})
        with urllib.request.urlopen(req, timeout=30) as r:
            return True, r.read().decode()[:200]
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code} {e.read().decode()[:200]}"
    except Exception as e:  # a failed notice must not break the call that has just finished
        return False, f"{type(e).__name__}: {e}"
