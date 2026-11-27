"""``localcode audit`` — a scope-checked, detection-only security review.

The command refuses to run without a scope file that names who authorized the
work and which targets are in scope. It then runs a fixed catalogue of read-only
tools against those targets and writes a Markdown report plus the raw evidence.

Nothing here aims itself: targets come from the scope, tools come from
:mod:`localcode.audit.tools`, and every command is re-validated against the scope
before it spawns.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import report, tools
from .runner import Runner
from .scope import KIND_RANGE, KIND_WILDCARD, ScopeError, load_scope

#: Typed by a person before anything runs, so an audit cannot start by accident.
CONFIRMATION = "AUTHORIZED"

TEMPLATE_HINT = """\
No usable scope file. An audit only runs against targets you have written down
and signed off, so create one first — the template is in SECURITY-AUDIT.md:

    # Engagement scope
    Authorized by: <your name or the client's>
    Authorization reference: <contract, ticket, approval id>
    Window: 2026-11-27 09:00 → 2026-11-28 18:00
    Targets (only these):
      - 10.0.0.0/24
      - staging.example.internal
    Forbidden: denial of service, brute force, data exfiltration

Then: localcode audit --scope SCOPE.md
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="localcode audit",
        description="Authorized, detection-only security review of in-scope targets.",
        epilog="Tools used: " + ", ".join(tool.key for tool in tools.TOOLS)
               + ". Missing tools are reported, never installed.",
    )
    parser.add_argument("--scope", default="SCOPE.md",
                        help="scope file describing the authorization (default: SCOPE.md)")
    parser.add_argument("--out", default="audit",
                        help="directory for the report and raw output (default: audit)")
    parser.add_argument("--category", action="append", choices=list(tools.CATEGORIES),
                        help="limit to one category (repeatable); default is every category")
    parser.add_argument("--timeout", type=float, default=300.0,
                        help="per-command timeout in seconds (default: 300)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and run nothing")
    parser.add_argument("--yes", action="store_true",
                        help="skip the typed confirmation; only when you have already confirmed")
    parser.add_argument("--json", action="store_true",
                        help="also write audit.json next to the report")
    return parser


def _confirm(scope_summary: str) -> bool:
    print(scope_summary)
    print()
    print("Only continue if you are authorized to test these targets.")
    if not sys.stdin.isatty():
        print(f"refusing to run without a terminal; pass --yes if you already confirmed.",
              file=sys.stderr)
        return False
    try:
        answer = input(f"Type {CONFIRMATION} to continue: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.upper() == CONFIRMATION


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        scope = load_scope(args.scope)
    except ScopeError as exc:
        print(f"localcode audit: {exc}", file=sys.stderr)
        print(TEMPLATE_HINT, file=sys.stderr)
        return 2

    try:
        scope.require_window()
    except ScopeError as exc:
        print(f"localcode audit: {exc}", file=sys.stderr)
        return 2

    if not args.yes and not _confirm(scope.summary()):
        print("localcode audit: not confirmed; nothing was run.", file=sys.stderr)
        return 2

    try:
        # Typed at parse time: a bare IP is a host, only a CIDR is a range, and a
        # wildcard pattern is not something a tool can be pointed at.
        targets = scope.resolved_targets()
        selected = tools.select(args.category)
    except ScopeError as exc:
        print(f"localcode audit: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"localcode audit: {exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser()
    runner = Runner(scope, out_dir / "raw", timeout=args.timeout, dry_run=args.dry_run)

    # Local evidence first: it needs no target and no network.
    if not args.category or "forensics" in args.category:
        for source in tools.FORENSIC_SOURCES:
            runner.run_local(source)

    for target in targets:
        for tool in selected:
            if tool.local:
                continue
            if target.kind == KIND_RANGE and not tool.accepts_range:
                runner.skip(tool, target.host,
                            "target is a CIDR range: only the port and vulnerability scans apply")
                continue
            if target.kind == KIND_WILDCARD:
                runner.skip(tool, target.host,
                            "target is a wildcard pattern, not a host: name a concrete host "
                            "or CIDR in the scope",
                            argv=())
                continue
            runner.run(tool, target.host)

    results = runner.results

    if args.dry_run:
        print(f"\nplan ({len(results)} commands, nothing was run):")
        for result in results:
            command = " ".join(result.argv) if result.argv else "(reads local logs)"
            note = f"  [{result.status}: {result.detail}]" if result.status != "planned" else ""
            print(f"  {result.tool:<14} {result.target:<28} {command}{note}")
        return 0

    generated = datetime.now(timezone.utc)
    report_path = report.write_report(
        scope, results, out_dir / "SECURITY_REPORT.md", generated=generated,
        platform_name=f"{sys.platform}",
    )

    if args.json:
        payload = {
            "generated": generated.isoformat(),
            "scope": {
                "source": str(scope.source),
                "authorized_by": scope.authorized_by,
                "targets": list(scope.targets),
                "window": [moment.isoformat() for moment in scope.window] if scope.window else None,
            },
            "results": [asdict(result) for result in results],
            "findings": [asdict(finding) for finding in report.all_findings(results)],
        }
        (out_dir / "audit.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    findings = report.all_findings(results)
    counts = {severity: sum(1 for f in findings if f.severity == severity)
              for severity in ("high", "medium", "low", "info")}
    print()
    print(f"ran {sum(1 for result in results if result.ran)} commands across {len(targets)} target(s)")
    print(f"findings: {counts['high']} high, {counts['medium']} medium, "
          f"{counts['low']} low, {counts['info']} info")
    for result in results:
        if result.status in {"missing", "skipped"}:
            print(f"{result.status} {result.tool} ({result.target}): {result.detail}")
    print(f"report: {report_path}")
    print(f"raw evidence: {runner.raw_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
