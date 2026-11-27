"""Run one tool against one in-scope host, and keep the evidence.

Every command goes through :meth:`Runner.run`, which re-validates the target
against the scope immediately before spawning anything. Commands are argv
lists, never shell strings, so a hostname can never turn into a pipeline.
"""
from __future__ import annotations

import re
import subprocess  # noqa: S404 - fixed argv, no shell, scope-checked inputs
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .scope import Scope, ScopeError, host_of
from .tools import Tool

#: Keep a hostile or chatty tool from filling the disk or the context.
MAX_CAPTURE = 200_000

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class RunResult:
    """What happened when one tool ran against one target."""

    tool: str
    category: str
    target: str
    argv: tuple[str, ...]
    status: str  # ok | failed | timeout | missing | planned | skipped
    output: str = ""
    detail: str = ""
    seconds: float = 0.0
    artifact: str = ""
    technique: str = ""

    @property
    def ran(self) -> bool:
        return self.status in {"ok", "failed", "timeout"}


@dataclass
class Runner:
    """Executes audit tools under one scope."""

    scope: Scope
    raw_dir: Path
    timeout: float = 300.0
    dry_run: bool = False
    results: list[RunResult] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.raw_dir = Path(self.raw_dir)
        self._log_path = self.raw_dir / "audit.log"

    # -- external tools ----------------------------------------------------
    def run(self, tool: Tool, target: str) -> RunResult:
        """Validate the target, then run the tool (or just plan it)."""
        host = self.scope.require_target(target)      # raises for out-of-scope
        self.scope.require_technique(tool.technique)  # raises for forbidden
        argv = tuple(tool.build(host))

        missing = tool.missing()
        if self.dry_run:
            # A plan lists every command, including the ones this machine cannot
            # run yet; the note says which binary is missing.
            result = RunResult(
                tool=tool.key, category=tool.category, target=host, argv=argv,
                status="planned", technique=tool.technique,
                detail="not installed: " + ", ".join(missing) if missing else "",
            )
            return self._remember(result)

        if missing:
            result = RunResult(
                tool=tool.key, category=tool.category, target=host, argv=argv,
                status="missing", technique=tool.technique,
                detail="not installed: " + ", ".join(missing),
            )
            return self._remember(result)

        started = time.monotonic()
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                list(argv),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=self.timeout,
                check=False,
            )
            seconds = time.monotonic() - started
            output = ((completed.stdout or "") + (completed.stderr or ""))[:MAX_CAPTURE]
            status = "ok" if completed.returncode == 0 else "failed"
            detail = "" if completed.returncode == 0 else f"exit {completed.returncode}"
        except FileNotFoundError as exc:
            seconds = time.monotonic() - started
            output, status, detail = "", "missing", str(exc)
        except subprocess.TimeoutExpired:
            seconds = time.monotonic() - started
            output, status, detail = "", "timeout", f"exceeded {self.timeout:g}s"

        result = RunResult(
            tool=tool.key, category=tool.category, target=host, argv=argv,
            status=status, output=output, detail=detail, seconds=round(seconds, 2),
            technique=tool.technique,
        )
        result.artifact = self._save(result)
        return self._remember(result)

    def skip(self, tool: Tool, target: str, reason: str,
             argv: tuple[str, ...] | None = None) -> RunResult:
        """Record a deliberately unrun command (a host-only tool on a range, say).

        ``argv`` defaults to the command the tool would have run; pass ``()`` when
        the target is not something the tool could run against at all.
        """
        host = host_of(target)
        result = RunResult(
            tool=tool.key, category=tool.category, target=host,
            argv=tuple(tool.build(host)) if argv is None else argv, status="skipped",
            detail=reason, technique=tool.technique,
        )
        return self._remember(result)

    # -- local evidence ----------------------------------------------------
    def run_local(self, source: dict) -> RunResult:
        """Read local evidence (this machine's logs). No target, no network."""
        key = str(source["key"])
        conservative = "log review"
        self.scope.require_technique(conservative)

        argv = tuple(source.get("argv") or ())  # type: ignore[arg-type]
        output, status, detail = "", "ok", ""

        for required in source.get("requires") or ():
            from shutil import which

            if which(str(required)) is None:
                status, detail = "missing", f"not installed: {required}"
                break

        if status == "ok" and not argv:
            path = self._find_log(source)
            if path is None:
                status = "missing"
                detail = "no readable log at " + ", ".join(source.get("paths") or ())  # type: ignore[arg-type]
            else:
                try:
                    text = Path(path).read_text(encoding="utf-8", errors="replace")
                    output = text[-MAX_CAPTURE:]
                    detail = str(path)
                except OSError as exc:
                    status, detail = "failed", str(exc)

        if status == "ok" and argv:
            if self.dry_run:
                status = "planned"
            else:
                try:
                    completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                        list(argv), stdin=subprocess.DEVNULL, capture_output=True,
                        text=True, errors="replace", timeout=self.timeout, check=False,
                    )
                    output = ((completed.stdout or "") + (completed.stderr or ""))[:MAX_CAPTURE]
                except (OSError, subprocess.TimeoutExpired) as exc:
                    status, detail = "failed", str(exc)

        result = RunResult(
            tool=key, category=str(source.get("category", "forensics")),
            target="localhost", argv=argv, status=status, output=output,
            detail=detail, technique=conservative,
        )
        if status in {"ok", "failed"} and output:
            result.artifact = self._save(result)
        return self._remember(result)

    def _find_log(self, source: dict) -> Path | None:
        for candidate in source.get("paths") or ():
            path = Path(str(candidate))
            if path.is_file():
                return path
        return None

    # -- bookkeeping -------------------------------------------------------
    def _remember(self, result: RunResult) -> RunResult:
        self.results.append(result)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        line = "\t".join([
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            result.status,
            result.tool,
            result.target,
            f"{result.seconds:g}s",
            result.detail.replace("\t", " "),
        ])
        try:
            with self._log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        return result

    def _save(self, result: RunResult) -> str:
        if not result.output:
            return ""
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        label = _SAFE_NAME.sub("-", f"{len(self.results):02d}-{result.tool}-{result.target}")
        path = self.raw_dir / f"{label}.txt"
        try:
            path.write_text(result.output, encoding="utf-8")
        except OSError:
            return ""
        return str(path)


def ensure_in_scope(scope: Scope, targets: list[str]) -> list[str]:
    """Validate every requested target up front, before any tool starts."""
    checked: list[str] = []
    for target in targets:
        host = scope.require_target(target)
        if host not in checked:
            checked.append(host)
    return checked


__all__ = ["MAX_CAPTURE", "RunResult", "Runner", "ensure_in_scope", "host_of", "ScopeError"]
