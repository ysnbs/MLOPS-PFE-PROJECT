"""Pull-request report for the ML pipeline: metrics, gate verdict and plots.

Used by .github/workflows/ml-pipeline.yml on the `yassine` branch (and by
pr-report.yml when a PR is opened). Not a pipeline stage: it only reads the
reports the stages wrote and talks to the GitHub REST API.

  python -m src.pr_report render  --outcome success|failure --sha SHA --run-url URL
  python -m src.pr_report comment --branch BRANCH
  python -m src.pr_report status  --sha SHA [--sha SHA2] --state success|failure --run-url URL
"""

import argparse
import base64
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .paths import (
    DATA_VALIDATION_REPORT,
    EVAL_PLOTS,
    GATE_REPORT,
    LATENCY_REPORT,
    REPORTS_DIR,
    TRAIN_PLOTS,
)
from .utils import read_json

MARKER = "<!-- fireguard-ml-report -->"
REPORT_MD = REPORTS_DIR / "pr_report.md"
PLOTS_BRANCH = "ml-reports"
STATUS_CONTEXT = "quality-gate"
API = "https://api.github.com"


def _read(path: Path) -> dict | None:
    return read_json(path) if path.exists() else None


def render(
    gate: dict | None,
    latency: dict | None,
    data: dict | None,
    outcome: str,
    diffs: str,
    images: dict[str, str],
    sha: str,
    run_url: str,
) -> str:
    """Markdown body of the PR comment (pure: everything it shows is passed in)."""
    passed = bool(gate and gate.get("passed")) and outcome == "success"
    verdict = (
        "✅ **Quality gate PASSED**: the model can be merged and registered."
        if passed
        else ("❌ **Quality gate FAILED**: the model is rejected, merging is blocked.")
    )
    lines = [
        MARKER,
        "## FireGuard ML pipeline",
        "",
        verdict,
        "",
        f"Commit `{sha[:7]}` · [pipeline run]({run_url})",
        "",
    ]

    if gate is None:
        lines += ["The pipeline stopped before the gate ran; see the run log.", ""]
    else:
        lines += [
            "### Gate checks",
            "",
            "| Check | Value | Threshold | Result |",
            "|---|---|---|---|",
        ]
        for check in gate["checks"]:
            mark = "✅" if check["passed"] else "❌"
            detail = f" ({check['detail']})" if check.get("detail") else ""
            lines.append(
                f"| `{check['name']}` | {check['value']} | {check['threshold']}{detail} | {mark} |"
            )
        lines += ["", f"Compared with: {gate['champion']}", ""]
    if latency:
        lines += [
            f"**Latency** ({latency['device']}, {latency['imgsz']} px): "
            f"p50 {latency['p50_ms']:.0f} ms · p95 {latency['p95_ms']:.0f} ms · "
            f"{latency['throughput_fps']:.1f} img/s",
            "",
        ]
    if data:
        state = "passed" if data.get("passed") else "FAILED"
        lines += [
            f"**Data validation** {state}; test set sha `{data.get('test_set_sha256', '?')[:12]}`",
            "",
        ]
    if diffs.strip():
        lines += [
            "<details><summary>Metrics and params vs <code>main</code></summary>",
            "",
            diffs.strip(),
            "",
            "</details>",
            "",
        ]
    if images:
        lines += ["### Plots", ""]
        lines += [f"**{name}**\n\n![{name}]({url})\n" for name, url in images.items()]
    return "\n".join(lines) + "\n"


def _dvc_diffs(base: str) -> str:
    """`dvc metrics diff` and `dvc params diff` against `base`, as Markdown."""
    parts = []
    for kind in ("metrics", "params"):
        result = subprocess.run(
            ["dvc", kind, "diff", base, "--md"], capture_output=True, text=True, check=False
        )
        if result.returncode == 0 and result.stdout.strip():
            parts.append(f"**{kind.capitalize()}**\n\n{result.stdout.strip()}")
    return "\n\n".join(parts)


class GitHub:
    """Minimal GitHub REST client using the workflow's GITHUB_TOKEN."""

    def __init__(self) -> None:
        self.token = os.environ["GITHUB_TOKEN"]
        self.repo = os.environ["GITHUB_REPOSITORY"]

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        request = urllib.request.Request(
            f"{API}/repos/{self.repo}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise RuntimeError(
                f"GitHub {method} {path}: {error.code} {error.read()[:300]}"
            ) from error
        return json.loads(payload) if payload else {}

    def upload_plots(self, sha: str) -> dict[str, str]:
        """Commit the plot images to the `ml-reports` branch; return name -> image URL."""
        if self.call("GET", f"/git/ref/heads/{PLOTS_BRANCH}") is None:
            main = self.call("GET", "/git/ref/heads/main")
            self.call(
                "POST",
                "/git/refs",
                {"ref": f"refs/heads/{PLOTS_BRANCH}", "sha": main["object"]["sha"]},
            )
        urls = {}
        for folder in (TRAIN_PLOTS, EVAL_PLOTS):
            for image in sorted(folder.glob("*.*")) if folder.exists() else []:
                path = f"pr-reports/{sha}/{folder.name}-{image.name}"
                existing = self.call("GET", f"/contents/{path}?ref={PLOTS_BRANCH}")
                body = {
                    "message": f"ML report plots for {sha[:7]}",
                    "content": base64.b64encode(image.read_bytes()).decode(),
                    "branch": PLOTS_BRANCH,
                }
                if existing:
                    body["sha"] = existing["sha"]
                self.call("PUT", f"/contents/{path}", body)
                # blob URL + ?raw=true renders for every viewer allowed to see the repo.
                urls[f"{folder.name}: {image.stem}"] = (
                    f"https://github.com/{self.repo}/blob/{PLOTS_BRANCH}/{path}?raw=true"
                )
        return urls

    def comment(self, branch: str, body: str) -> str:
        owner = self.repo.split("/")[0]
        pulls = self.call("GET", f"/pulls?state=open&base=main&head={owner}:{branch}") or []
        if not pulls:
            return f"no open pull request from {branch} to main; comment skipped"
        number = pulls[0]["number"]
        comments = self.call("GET", f"/issues/{number}/comments?per_page=100") or []
        mine = next((c for c in comments if MARKER in c.get("body", "")), None)
        if mine:
            self.call("PATCH", f"/issues/comments/{mine['id']}", {"body": body})
            return f"updated report on PR #{number}"
        self.call("POST", f"/issues/{number}/comments", {"body": body})
        return f"posted report on PR #{number}"

    def status(self, sha: str, state: str, run_url: str) -> None:
        description = (
            "Model passed the quality gate"
            if state == "success"
            else ("Model rejected by the quality gate")
        )
        self.call(
            "POST",
            f"/statuses/{sha}",
            {
                "state": state,
                "context": STATUS_CONTEXT,
                "description": description,
                "target_url": run_url,
            },
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    render_cmd = sub.add_parser("render", help="write reports/pr_report.md (uploads plots)")
    render_cmd.add_argument("--outcome", required=True, choices=("success", "failure"))
    render_cmd.add_argument("--sha", required=True)
    render_cmd.add_argument("--run-url", required=True)
    render_cmd.add_argument("--base", default="origin/main")
    comment_cmd = sub.add_parser("comment", help="post reports/pr_report.md on the open PR")
    comment_cmd.add_argument("--branch", required=True)
    status_cmd = sub.add_parser("status", help="set the quality-gate commit status")
    status_cmd.add_argument("--sha", required=True, action="append")
    status_cmd.add_argument("--state", required=True, choices=("success", "failure"))
    status_cmd.add_argument("--run-url", required=True)
    args = parser.parse_args()

    if args.command == "render":
        images = GitHub().upload_plots(args.sha)
        body = render(
            _read(GATE_REPORT),
            _read(LATENCY_REPORT),
            _read(DATA_VALIDATION_REPORT),
            args.outcome,
            _dvc_diffs(args.base),
            images,
            args.sha,
            args.run_url,
        )
        REPORT_MD.write_text(body, encoding="utf-8")
        print(f"wrote {REPORT_MD}")
    elif args.command == "comment":
        if not REPORT_MD.exists():
            raise SystemExit(f"{REPORT_MD} not found; the pipeline has not reported yet")
        print(GitHub().comment(args.branch, REPORT_MD.read_text(encoding="utf-8")))
    else:
        client = GitHub()
        for sha in args.sha:
            client.status(sha, args.state, args.run_url)
        print(f"{STATUS_CONTEXT} = {args.state} on {', '.join(s[:7] for s in args.sha)}")


if __name__ == "__main__":
    main()
