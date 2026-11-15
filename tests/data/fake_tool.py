"""Small offline stand-in for test toolchains in runner integration tests."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from xml.sax.saxutils import escape

tool, args = sys.argv[1], sys.argv[2:]
with Path(os.environ["P2A_FAKE_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(
        json.dumps(
            {
                "tool": tool,
                "args": args,
                "cwd": str(Path.cwd()),
                "env": {
                    key: os.environ.get(key)
                    for key in (
                        "CARGO_TARGET_DIR",
                        "CARGO_NET_OFFLINE",
                        "GOCACHE",
                        "GOPROXY",
                        "JEST_JUNIT_OUTPUT_FILE",
                        "npm_config_offline",
                        "npm_config_cache",
                        "VITEST_FS_MODULE_CACHE",
                        "BUNDLE_FROZEN",
                        "BUNDLE_APP_CONFIG",
                    )
                },
            }
        )
        + "\n"
    )

classname = os.environ["P2A_FAKE_CLASS"]
name = os.environ["P2A_FAKE_NAME"]
frame = os.environ["P2A_FAKE_FRAME"]
junit = (
    f'<testsuites><testsuite><testcase classname="{escape(classname)}" name="{escape(name)}">'
    f'<failure message="broken">{escape(frame)}</failure></testcase></testsuite></testsuites>'
)


def after(flag: str) -> str:
    return args[args.index(flag) + 1]


if tool == "mvn":
    out = Path("target/surefire-reports/TEST-example.xml")
elif tool == "gradle":
    out = Path("build/test-results/test/TEST-example.xml")
elif tool == "npx":
    out = (
        Path(os.environ["JEST_JUNIT_OUTPUT_FILE"])
        if args[0] == "jest"
        else Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("--outputFile=")))
    )
elif tool == "ctest":
    out = Path(after("--output-junit"))
elif tool == "bundle":
    out = Path(after("--out"))
elif tool == "cmake":
    if os.environ.get("P2A_FAIL_BUILD") == "1":
        print("configure failed deliberately")
        raise SystemExit(3)
    build = Path(after("-B")) if "-B" in args else Path(after("--build"))
    build.mkdir(parents=True, exist_ok=True)
    (build / "built.txt").write_text("built", encoding="utf-8")
    sys.exit(0)
elif tool == "go":
    print(
        json.dumps({"Action": "output", "Package": classname, "Test": name, "Output": frame + "\n"})
    )
    print(json.dumps({"Action": "fail", "Package": classname, "Test": name}))
    sys.exit(1)
elif tool == "cargo":
    target = Path(os.environ["CARGO_TARGET_DIR"])
    target.mkdir(parents=True, exist_ok=True)
    (target / "built.txt").write_text("built", encoding="utf-8")
    full = classname + "::" + name
    print(
        f"test {full} ... FAILED\n\nfailures:\n\n---- {full} stdout ----\n"
        f"thread '{full}' panicked at {frame}\nbroken\n\nfailures:\n    {full}"
    )
    sys.exit(1)
elif tool == "dotnet":
    out = Path(after("--results-directory")) / next(
        arg.split("=", 1)[1] for arg in args if arg.startswith("trx;LogFileName=")
    )
    junit = (
        '<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">'
        f'<TestDefinitions><UnitTest id="1"><TestMethod className="{escape(classname)}"/>'
        f'</UnitTest></TestDefinitions><Results><UnitTestResult testId="1" '
        f'testName="{escape(name)}" '
        f'outcome="Failed"><Output><ErrorInfo><Message>broken</Message>'
        f"<StackTrace>{escape(frame)}</StackTrace></ErrorInfo></Output>"
        "</UnitTestResult></Results></TestRun>"
    )
else:
    raise SystemExit("unknown fake tool")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(junit, encoding="utf-8")
raise SystemExit(1)
