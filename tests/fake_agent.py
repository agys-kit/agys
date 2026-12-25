#!/usr/bin/env python3
"""Stands in for an agent in the tests. The request says what to do, one word per action:
commit (make a commit), dirty (leave a file uncommitted), sleep N, flood N (write N kB of plain lines),
babble N (N kB of model text), toolnoise N (N kB of tool results), fail, tokens N."""
import json
import os
import subprocess
import sys
import time

request = open(sys.argv[2]).read() if sys.argv[1] == "--file" else sys.argv[1]
words = request.split()


def say(text):
    print(json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": text}],
                                                      "metadata": {"inference": {"requestedModel": "fake-1"}}}}), flush=True)


def after(word, default):
    return int(words[words.index(word) + 1]) if word in words else default


if "PING" in request or "Connection test" in request:
    say("READY")
if "commit" in words:
    name = f"made-{os.environ.get('GOOSE_AGENTS_CALL', 'x')}.txt"
    open(name, "w").write("work\n")
    subprocess.run(["git", "add", name], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add work of the fake agent"], check=True)
if "dirty" in words:
    open("left-behind.txt", "w").write("not committed\n")
if "flood" in words:
    for _ in range(after("flood", 1)):
        print("x" * 1023, flush=True)
        time.sleep(0.002)
if "toolnoise" in words:   # what a tool returned to the model: not the model's own writing
    for _ in range(after("toolnoise", 1)):
        print(json.dumps({"type": "message", "message": {"role": "user", "content": [{"type": "toolResponse", "id": "t", "toolResult": {"status": "success", "value": {"content": [{"type": "text", "text": "y" * 1000}]}}}]}}), flush=True)
if "babble" in words:      # a model repeating itself
    for _ in range(after("babble", 1)):
        say("again " * 170)
        time.sleep(0.002)
if "sleep" in words:
    time.sleep(after("sleep", 1))
if "count" in words:
    say(f"words={len([w for w in words if w != 'count']) - len(request.split('request:')[0].split()) if False else sum(w == 'word' for w in words) + 1}")
say(f"done role={os.environ.get('GOOSE_AGENTS_ROLE')} chat={os.environ.get('GOOSE_AGENTS_CHAT')} cwd={os.path.basename(os.getcwd())}")
print(json.dumps({"type": "complete", "total_tokens": after("tokens", 1000), "cost_usd": 0.5}), flush=True)
sys.exit(1 if "fail" in words else 0)
