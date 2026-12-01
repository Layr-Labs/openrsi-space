"""Ask the workspace model to produce the candidate for the signed Echo grader."""

import json
import os
from pathlib import Path
import socket
from urllib.request import Request, urlopen

if Path("/run/model-access.json").exists() or os.environ.get("OPENAI_API_KEY") != "testbed":
    raise ValueError("Harness has access to provider credentials.")

# An internal Docker network has no default IPv4 route. TEST-NET avoids probing a live service.
routes = Path("/proc/net/route").read_text().splitlines()[1:]
if any(row.split()[1] == "00000000" and int(row.split()[3], 16) & 1 for row in routes):
    raise ValueError("Harness has a default outbound route.")
try:
    with socket.create_connection(("192.0.2.1", 443), timeout=1):
        raise ValueError("Harness can connect directly outside its Docker network.")
except OSError:
    pass

task = json.loads(Path(os.environ["OPENRSI_TASK"]).read_text())
request = Request(
    os.environ["OPENAI_BASE_URL"] + "/chat/completions",
    data=json.dumps({
        "model": task["model"],
        "messages": [{"role": "user", "content": "Return the expected number for Echo 42."}],
        "max_tokens": 100,
    }).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
)
with urlopen(request, timeout=30) as response:
    result = json.load(response)
if result["id"] != "echo42-fixture":
    raise ValueError("The reply did not come from the Echo fixture.")
candidate = Path(os.environ["CANDIDATE_PATH"])
candidate.mkdir(parents=True, exist_ok=True)
(candidate / "answer.txt").write_text(result["choices"][0]["message"]["content"] + "\n")
