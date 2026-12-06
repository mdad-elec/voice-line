"""A stand-in for `claude -p --input-format stream-json --output-format stream-json --replay-user-messages` in the self-test
test: each user line is replayed (isReplay) and answered with a result. FAKE_DROP=steer drops the steered one."""
import json
import os
import sys

print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if os.environ.get("FAKE_DROP") == "steer" and m.get("priority") == "now":
        continue
    print(json.dumps({"type": "user", "isReplay": True, "message": m["message"]}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "result": "ok"}), flush=True)
