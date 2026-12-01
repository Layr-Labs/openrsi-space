"""Invoke pinned Problems validators in the sandboxed Workspace interpreter."""

import json
from pathlib import Path
import sys


def main():
    tools, operation, source, *args = sys.argv[1:]
    sys.path.insert(0, str(Path(tools) / "script"))
    path = Path(source)
    if operation == "signatures":
        from problem_delivery import package_api

        public_key, = args
        metadata = json.loads(path.read_bytes())
        verify = package_api().verify
        for envelope in metadata["packages"]:
            verify(envelope, public_key)
    elif operation == "harness":
        from problem import digest, source_files

        print(digest(source_files(path)))
    else:
        raise ValueError(f"Unknown Problems check: {operation}")


if __name__ == "__main__":
    main()
