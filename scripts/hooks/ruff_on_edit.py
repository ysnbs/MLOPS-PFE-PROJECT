"""Claude Code PostToolUse hook: fix and format an edited Python file with ruff.

Reads the hook payload on stdin. For *.py files it runs `ruff check --fix` and
`ruff format`, then reports any issue ruff could not fix back to Claude.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUFF = ROOT / "venv" / "Scripts" / "ruff.exe"


def main() -> None:
    payload = json.load(sys.stdin)
    path = payload.get("tool_input", {}).get("file_path") or ""
    if not path.endswith(".py") or not RUFF.exists():
        return
    target = Path(path)
    if not target.exists() or ROOT not in target.resolve().parents:
        return

    for args in (["check", "--fix"], ["format"]):
        subprocess.run([RUFF, *args, "--quiet", target], cwd=ROOT, capture_output=True, check=False)
    left = subprocess.run(
        [RUFF, "check", "--output-format", "concise", target],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if left.returncode:
        context = f"ruff issues left in {target.name}:\n{left.stdout.strip()}"
        output = {
            "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": context}
        }
        print(json.dumps(output))


if __name__ == "__main__":
    main()
