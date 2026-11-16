"""Offline fake static checker for P5 integration tests."""

import json
import os
import sys
import time
from pathlib import Path

name, *args = sys.argv[1:]
with Path(os.environ["P5_TOOL_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(
        json.dumps(
            {
                "name": name,
                "args": args,
                "cwd": str(Path.cwd()),
                "env": {
                    key: os.environ.get(key)
                    for key in (
                        "CARGO_TARGET_DIR",
                        "CARGO_HOME",
                        "CARGO_NET_OFFLINE",
                        "GOCACHE",
                        "GOMODCACHE",
                        "GOPROXY",
                        "npm_config_offline",
                        "npm_config_cache",
                        "TEMP",
                        "XDG_CACHE_HOME",
                    )
                },
            }
        )
        + "\n"
    )
if name == "cmake" and "-S" in args:
    raise SystemExit(0)
if name == "mypy" and os.environ.get("P5_MYPY_FALLBACK") == "1" and "--output" in args:
    print("error: unrecognized arguments: --output json", file=sys.stderr)
    raise SystemExit(2)
if os.environ.get("P5_TOOL_SLEEP"):
    time.sleep(float(os.environ["P5_TOOL_SLEEP"]))
output_file = os.environ.get("P5_TOOL_OUTPUT_FILE")
print(
    Path(output_file).read_text(encoding="utf-8")
    if output_file
    else os.environ.get("P5_TOOL_OUTPUT", "")
)
raise SystemExit(int(os.environ.get("P5_TOOL_EXIT", "1")))
