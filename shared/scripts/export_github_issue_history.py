#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import sys
from typing import Any, Callable


class IssueHistoryExportError(RuntimeError):
    pass


def _run_gh_json(args: list[str]) -> Any:
    if shutil.which("gh") is None:
        raise IssueHistoryExportError(
            "GitHub CLI 'gh' was not found. Install/authenticate gh before exporting private issue history."
        )
    proc = subprocess.run(
        ["gh", *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "unknown gh error").strip()
        raise IssueHistoryExportError(f"gh {' '.join(args)} failed: {detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise IssueHistoryExportError(
            f"gh {' '.join(args)} returned invalid JSON: {exc}"
        ) from exc


def export_issue_history(
    output: Path,
    *,
    limit: int = 1000,
    repo: str | None = None,
    events: bool = False,
    runner: Callable[[list[str]], Any] = _run_gh_json,
) -> list[dict[str, Any]]:
    if limit < 1:
        raise IssueHistoryExportError("Issue-history limit must be at least 1")

    repo_args = ["--repo", repo] if repo else []
    rows = runner(
        [
            "issue",
            "list",
            "--state",
            "all",
            "--limit",
            str(limit),
            "--json",
            "number",
            *repo_args,
        ]
    )
    if not isinstance(rows, list):
        raise IssueHistoryExportError("gh issue list did not return a JSON list")
    if len(rows) >= limit:
        raise IssueHistoryExportError(
            f"gh issue list returned {len(rows)} issue(s), reaching the configured limit {limit}; "
            "rerun with a larger ISSUE_HISTORY_LIMIT so the export cannot be silently truncated"
        )

    issue_numbers = sorted(
        {int(row["number"]) for row in rows if isinstance(row, dict) and row.get("number") is not None},
        reverse=True,
    )
    if len(issue_numbers) != len(rows):
        raise IssueHistoryExportError("Issue list contained a missing or duplicate issue number")

    issues: list[dict[str, Any]] = []
    fields = ("number,title,state,url,createdAt,updatedAt,closedAt,author,assignees,"
              "labels,milestone,body,comments")
    for number in issue_numbers:
        issue = runner(
            [
                "issue",
                "view",
                str(number),
                "--json",
                fields,
                *repo_args,
            ]
        )
        if not isinstance(issue, dict) or int(issue.get("number", -1)) != number:
            raise IssueHistoryExportError(f"Issue #{number} returned an unexpected payload")
        issues.append(issue)

    if repo and events:
        # Close reason and cross-references are only available from the REST API.
        for issue in issues:
            path = f"repos/{repo}/issues/{issue['number']}"
            issue["stateReason"] = runner(["api", path]).get("state_reason")
            timeline: list[dict[str, Any]] = []
            for page in range(1, limit + 1):
                batch = runner(["api", f"{path}/timeline?per_page=100&page={page}"])
                timeline += batch
                if len(batch) < 100:
                    break
            issue["crossReferences"] = sorted({int(e["source"]["issue"]["number"]) for e in timeline
                                               if e.get("event") == "cross-referenced"})

    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{output.name}.",
            suffix=".tmp",
            dir=output.parent,
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(issues, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, output)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    return issues


PULL_FIELDS = ("number,title,state,url,createdAt,updatedAt,closedAt,mergedAt,author,labels,milestone,"
               "body,comments,reviews,baseRefName,headRefName,headRefOid,mergeCommit")


def export_pull_history(
    output: Path,
    *,
    repo: str,
    limit: int = 1000,
    runner: Callable[[list[str]], Any] = _run_gh_json,
) -> list[dict[str, Any]]:
    """Export pull requests with reviews and inline review comments."""
    rows = runner(["pr", "list", "--state", "all", "--limit", str(limit), "--json", "number", "--repo", repo])
    if not isinstance(rows, list) or len(rows) >= limit:
        raise IssueHistoryExportError("gh pr list was not a complete JSON list; raise the limit")
    pulls = [runner(["pr", "view", str(number), "--json", PULL_FIELDS, "--repo", repo])
             for number in sorted((int(row["number"]) for row in rows), reverse=True)]
    inline: list[dict[str, Any]] = []
    for page in range(1, limit + 1):
        batch = runner(["api", f"repos/{repo}/pulls/comments?per_page=100&page={page}"])
        inline += batch
        if len(batch) < 100:
            break
    for pull in pulls:
        suffix = f"/pulls/{pull['number']}"
        # Relationships as written; older gh releases cannot report GitHub's own links.
        notes = [n.get("body") or "" for key in ("comments", "reviews") for n in pull.get(key) or []]
        notes += [c.get("body") or "" for c in inline if str(c.get("pull_request_url", "")).endswith(suffix)]
        text = "\n".join([pull.get('title') or '', pull.get('body') or '', *notes])
        pull["referencedIssues"] = sorted({int(n) for n in re.findall(r"(?<![\w&/])#(\d+)\b", text)})
        pull["reviewComments"] = [c for c in inline if str(c.get("pull_request_url", "")).endswith(suffix)]
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f".{output.name}.tmp")
    partial.write_text(json.dumps(pulls, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(partial, output)
    return pulls


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Export every GitHub issue and comment visible to the authenticated gh session as one valid JSON array. "
            "The destination is replaced atomically only after the full export succeeds."
        )
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--pulls-output", type=Path, help="also export pull requests (requires --repo)")
    parser.add_argument("--events", action="store_true",
                        help="also record close reasons and cross-references (requires --repo)")
    parser.add_argument("--repo", help="Optional OWNER/REPO; defaults to the repository inferred by gh")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.pulls_output and not args.repo:
        print("--pulls-output requires --repo", file=sys.stderr)
        return 2
    try:
        issues = export_issue_history(args.output, limit=args.limit, repo=args.repo, events=args.events)
        print(f"Wrote {len(issues)} GitHub issue(s), including comments, to {args.output.expanduser().resolve()}")
        if args.pulls_output:
            pulls = export_pull_history(args.pulls_output, repo=args.repo, limit=args.limit)
            print(f"Wrote {len(pulls)} pull request(s) to {args.pulls_output.expanduser().resolve()}")
        return 0
    except IssueHistoryExportError as exc:
        print(f"GitHub issue-history export error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
