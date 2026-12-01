"""Run a named group sequentially through the existing Mac host protocol."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import jobs


def run(request, directory):
    count = request.pop("repeat")
    if type(count) is not int or not 2 <= count <= 24:
        raise ValueError("Repeat must be between 2 and 24.")
    config = request["config"]
    command = [config["python"], "-B", str(Path(config["enchantment"]) / "runner/host.py")]
    base_name = request["params"]["run_name"]
    ids, completed = [], 0
    result = {}
    for index in range(1, count + 1):
        suffix = f" [{index}/{count}]"
        current = {**request, "params": {**request["params"],
                   "run_name": base_name[:120-len(suffix)].rstrip() + suffix}}
        jobs.write(directory / "batch-progress.json", {
            "run_ids": ids, "completed_repeats": completed, "total_repeats": count})
        with tempfile.TemporaryFile() as output:
            process = subprocess.run(command, input=json.dumps(current).encode(), stdout=output)
            output.seek(0)
            raw = output.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("Host response exceeds 4 MiB.")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Host returned an invalid run result.")
        jobs.write(directory / f"repeat-{index}.json", result)
        if result.get("id"):
            ids.append(result["id"])
        success = (process.returncode == 0 and result.get("status") == "completed"
                   and not result.get("error")
                   and (not current["params"].get("attestation") or result.get("official") is True
                        or (current["params"].get("submission_mode") == "manual"
                            and result.get("verification") == "ready_to_submit")))
        if success:
            completed += 1
        jobs.write(directory / "batch-progress.json", {
            "run_ids": ids, "completed_repeats": completed, "total_repeats": count})
        if not success:
            # Preserve the failure and leave the remaining repeats unstarted.
            break
    return {**result, "run_ids": ids, "completed_repeats": completed, "total_repeats": count}


if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin), Path(sys.argv[1]))))
    except Exception as error:
        print(json.dumps({"error": str(error)}))
        raise SystemExit(1)
