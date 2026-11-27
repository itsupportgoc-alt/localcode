"""Audit mode: scope enforcement, evidence handling and CLI refusals.

Everything here is offline and hermetic — no scan ever runs. The point of these
tests is the safety contract: no scope, no run; out-of-scope target, no run;
forbidden technique, no run.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from localcode.audit import cli, report, tools
from localcode.audit.runner import Runner, ensure_in_scope
from localcode.audit.scope import (
    KIND_HOST,
    KIND_RANGE,
    KIND_WILDCARD,
    Scope,
    ScopeError,
    entry_kind,
    host_of,
    load_scope,
    parse_scope,
)

SCOPE_TEXT = """\
# Engagement scope

Authorized by: Test Owner
Authorization reference: ENG-42
Window: 2026-01-01 00:00 → 2030-01-01 00:00
Targets (only these):
  - 10.0.0.0/24
  - staging.example.internal
  - "*.lab.example.internal"
Excluded:
  - 10.0.0.9
Allowed techniques:
  - port scan
  - tls handshake
Forbidden: denial of service, brute force
Report to: security@example.test
"""


def scope(**overrides) -> Scope:
    parsed = parse_scope(SCOPE_TEXT, "SCOPE.md")
    if not overrides:
        return parsed
    fields = {
        "source": parsed.source,
        "authorized_by": parsed.authorized_by,
        "targets": parsed.targets,
        "allowed": parsed.allowed,
        "forbidden": parsed.forbidden,
        "excluded": parsed.excluded,
        "window": parsed.window,
        "report_to": parsed.report_to,
        "authorization_reference": parsed.authorization_reference,
    }
    fields.update(overrides)
    return Scope(**fields)


# ── scope parsing ───────────────────────────────────────────────────────────

def test_parses_every_field() -> None:
    parsed = parse_scope(SCOPE_TEXT, "SCOPE.md")
    assert parsed.authorized_by == "Test Owner"
    assert parsed.authorization_reference == "ENG-42"
    assert "10.0.0.0/24" in parsed.targets
    assert "staging.example.internal" in parsed.targets
    assert "10.0.0.9" in parsed.excluded
    assert "port scan" in parsed.allowed
    assert "denial of service" in parsed.forbidden
    assert parsed.report_to == "security@example.test"
    assert parsed.window is not None
    assert parsed.window[1] > parsed.window[0]


def test_missing_authorization_fails_closed() -> None:
    with pytest.raises(ScopeError, match="Authorized by"):
        parse_scope("Targets:\n  - example.test\n")


def test_missing_targets_fails_closed() -> None:
    with pytest.raises(ScopeError, match="no targets"):
        parse_scope("Authorized by: Someone\n")


def test_load_scope_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "SCOPE.md"
    path.write_text("Authorized by: Someone\n", encoding="utf-8")
    with pytest.raises(ScopeError) as error:
        load_scope(path)
    assert str(path) in str(error.value)


# ── target matching ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("target", [
    "10.0.0.1",
    "http://10.0.0.7:8443/admin",
    "staging.example.internal",
    "https://staging.example.internal/login",
    "api.lab.example.internal",
])
def test_in_scope_targets_pass(target: str) -> None:
    assert scope().require_target(target)


@pytest.mark.parametrize("target", [
    "10.1.0.1",
    "10.0.0.9",          # explicitly excluded inside an allowed CIDR
    "prod.example.internal",
    "lab.example.internal.evil.test",
])
def test_out_of_scope_targets_are_refused(target: str) -> None:
    with pytest.raises(ScopeError, match="not in scope"):
        scope().require_target(target)


def test_host_of_handles_urls_ports_and_ipv6() -> None:
    assert host_of("https://Example.COM:8443/x") == "example.com"
    assert host_of("example.com:22") == "example.com"
    assert host_of("[::1]:443") == "::1"
    assert host_of("10.0.0.0/24") == "10.0.0.0/24"


# ── entry types ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("entry, kind", [
    ("10.0.0.1", KIND_HOST),            # a bare IP is one host, not a /32 range
    ("10.0.0.0/24", KIND_RANGE),
    ("10.0.0.1/32", KIND_RANGE),        # an explicit prefix is a range entry
    ("staging.example.internal", KIND_HOST),
    ("https://staging.example.internal:8443/login", KIND_HOST),
    ("*.lab.example.internal", KIND_WILDCARD),
    ("not-a-cidr/thing", KIND_HOST),
])
def test_entry_kind(entry: str, kind: str) -> None:
    assert entry_kind(entry) == kind


def test_scope_types_its_targets_at_parse_time() -> None:
    kinds = {target.host: target.kind for target in scope().target_entries}
    assert kinds["10.0.0.0/24"] == KIND_RANGE
    assert kinds["staging.example.internal"] == KIND_HOST
    assert kinds["*.lab.example.internal"] == KIND_WILDCARD


def test_hand_built_scope_types_its_targets_too() -> None:
    built = Scope(source=Path("SCOPE.md"), authorized_by="Someone",
                  targets=("192.0.2.10", "192.0.2.0/28"))
    kinds = {target.host: target.kind for target in built.target_entries}
    assert kinds == {"192.0.2.10": KIND_HOST, "192.0.2.0/28": KIND_RANGE}


def test_duplicate_targets_are_collapsed() -> None:
    parsed = scope()
    hosts = ensure_in_scope(parsed, ["10.0.0.1", "10.0.0.1", "https://10.0.0.1/"])
    assert hosts == ["10.0.0.1"]


# ── time window and forbidden techniques ────────────────────────────────────

def test_outside_the_window_is_refused() -> None:
    start = datetime.now(timezone.utc) + timedelta(days=1)
    parsed = scope(window=(start, start + timedelta(hours=1)))
    with pytest.raises(ScopeError, match="outside the authorized window"):
        parsed.require_window()


def test_inside_the_window_is_allowed() -> None:
    now = datetime.now(timezone.utc)
    scope(window=(now - timedelta(hours=1), now + timedelta(hours=1))).require_window()


def test_forbidden_technique_is_refused() -> None:
    with pytest.raises(ScopeError, match="forbidden"):
        scope().require_technique("brute force login")


def test_allowed_technique_is_not_refused() -> None:
    scope().require_technique("tls handshake")


# ── runner ──────────────────────────────────────────────────────────────────

def test_out_of_scope_target_never_reaches_subprocess(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    def explode(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("subprocess must not run for an out-of-scope target")

    monkeypatch.setattr(subprocess, "run", explode)
    runner = Runner(scope(), tmp_path / "raw")
    with pytest.raises(ScopeError, match="not in scope"):
        runner.run(tools.TOOLS[0], "203.0.113.5")


def test_forbidden_tool_is_refused_before_running(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    tool = tools.Tool("scan", "surface", (), lambda host: ["nmap", host], "brute force", "x")
    with pytest.raises(ScopeError, match="forbidden"):
        Runner(scope(), tmp_path / "raw").run(tool, "10.0.0.1")


def test_dry_run_plans_without_executing(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("dry run must not execute"))
    runner = Runner(scope(), tmp_path / "raw", dry_run=True)
    result = runner.run(tools.TOOLS[0], "10.0.0.1")
    assert result.status == "planned"
    assert result.output == ""
    assert (tmp_path / "raw" / "audit.log").exists()


def test_missing_binary_is_reported_not_installed(tmp_path: Path) -> None:
    tool = tools.Tool("ghost", "dns", ("definitely-not-a-real-binary-xyz",),
                      lambda host: ["definitely-not-a-real-binary-xyz", host], "dns lookup", "x")
    result = Runner(scope(), tmp_path / "raw").run(tool, "10.0.0.1")
    assert result.status == "missing"
    assert "not installed" in result.detail


# ── findings and report ─────────────────────────────────────────────────────

def fake_result(tool: str, output: str, status: str = "ok") -> report.RunResult:
    return report.RunResult(
        tool=tool, category="surface", target="10.0.0.1",
        argv=("tool", "10.0.0.1"), status=status, output=output,
        artifact="audit/raw/01.txt",
    )


def test_nmap_findings_flag_risky_ports() -> None:
    output = "22/tcp open ssh OpenSSH 8.9\n3306/tcp open mysql MySQL 8.0.32\n9999/tcp open xyz"
    findings = report.findings_for(fake_result("nmap-surface", output))
    titles = {finding.title for finding in findings}
    assert any("3306" in title and "MySQL" in title for title in titles)
    assert any("22/tcp" in title for title in titles)
    assert any(finding.severity == "info" and "9999" in finding.title for finding in findings)


def test_missing_security_headers_are_findings() -> None:
    output = "HTTP/1.1 200 OK\nserver: nginx/1.18.0\ncontent-type: text/html\n"
    findings = report.findings_for(fake_result("web-headers", output))
    titles = " ".join(finding.title.lower() for finding in findings)
    assert "strict-transport-security" in titles
    assert "content-security-policy" in titles
    assert any("banner" in finding.title.lower() for finding in findings)


def test_failed_run_produces_no_findings() -> None:
    """A refused connection must not look like five missing headers."""
    failed = fake_result("web-headers", "curl: (60) SSL certificate problem", status="failed")
    assert report.findings_for(failed) == []


def test_non_http_output_produces_no_header_findings() -> None:
    assert report.findings_for(fake_result("web-headers", "some unrelated text")) == []


def test_expired_certificate_is_high_severity() -> None:
    output = ("CONNECTION ESTABLISHED\nProtocol version: TLSv1.3\n"
              "Cipher: TLS_AES_256_GCM_SHA384\nnotAfter=Jan  1 00:00:00 2020 GMT\n")
    findings = report.findings_for(fake_result("tls-handshake", output))
    assert any(f.severity == "high" and "expired" in f.title.lower() for f in findings)


def test_report_contains_scope_evidence_and_limits(tmp_path: Path) -> None:
    results = [
        fake_result("nmap-surface", "23/tcp open telnet"),
        fake_result("web-headers", "HTTP/1.1 200 OK\n"),
    ]
    path = report.write_report(scope(), results, tmp_path / "SECURITY_REPORT.md")
    text = path.read_text(encoding="utf-8")
    assert "Test Owner" in text
    assert "23/tcp" in text
    assert "audit/raw/01.txt" in text
    assert "detection-only" in text
    assert "Recommended defensive actions" in text


def test_clean_run_still_says_it_is_not_a_guarantee() -> None:
    tips = report.recommendations([fake_result("nmap-surface", "nothing here")])
    assert "not a guarantee" in " ".join(tips)


# ── CLI refusals ────────────────────────────────────────────────────────────

def test_cli_without_scope_exits_2(tmp_path: Path, capsys) -> None:
    assert cli.main(["--scope", str(tmp_path / "missing.md")]) == 2
    captured = capsys.readouterr()
    assert "No usable scope file" in captured.err


def test_cli_outside_window_exits_2(tmp_path: Path, capsys) -> None:
    path = tmp_path / "SCOPE.md"
    path.write_text(SCOPE_TEXT.replace(
        "2026-01-01 00:00 → 2030-01-01 00:00", "2020-01-01 00:00 → 2020-01-02 00:00"
    ), encoding="utf-8")
    assert cli.main(["--scope", str(path), "--yes"]) == 2
    assert "outside the authorized window" in capsys.readouterr().err


def test_cli_dry_run_plans_nothing(tmp_path: Path, capsys, monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("dry run must not execute"))
    path = tmp_path / "SCOPE.md"
    path.write_text(SCOPE_TEXT, encoding="utf-8")
    assert cli.main(["--scope", str(path), "--out", str(tmp_path / "audit"),
                     "--dry-run", "--yes", "--category", "dns"]) == 0
    output = capsys.readouterr().out
    assert "plan" in output
    assert "dns-a" in output
    assert "staging.example.internal" in output


def single_target_scope(target: str) -> str:
    """A minimal valid scope with exactly one target entry."""
    return (
        "Authorized by: Test Owner\n"
        "Window: 2020-01-01 00:00 → 2030-01-01 00:00\n"
        f"Targets:\n  - {target}\n"
    )


HOST_ONLY_TOOLS = ("dns-a", "tls-handshake", "tls-legacy", "web-headers", "nuclei")
RANGE_TOOLS = ("nmap-surface", "nmap-vuln")


def plan_rows(tmp_path: Path, scope_text: str) -> dict[str, list[tuple[str, str]]]:
    """Run a dry-run audit and read the plan back out of audit.log."""
    path = tmp_path / "SCOPE.md"
    path.write_text(scope_text, encoding="utf-8")
    out = tmp_path / "audit"
    assert cli.main(["--scope", str(path), "--out", str(out), "--dry-run", "--yes"]) == 0
    rows: dict[str, list[tuple[str, str]]] = {}
    for line in (out / "raw" / "audit.log").read_text(encoding="utf-8").splitlines():
        fields = line.split("\t")
        if len(fields) < 4:
            continue
        status, tool, target = fields[1], fields[2], fields[3]
        if tool in {"auth-log", "journal-ssh"}:
            continue  # local evidence, not a target entry
        rows.setdefault(tool, []).append((status, target))
    return rows


def test_plain_hostname_gets_every_tool_category(tmp_path: Path) -> None:
    rows = plan_rows(tmp_path, single_target_scope("staging.example.internal"))
    for tool in RANGE_TOOLS + HOST_ONLY_TOOLS:
        assert tool in rows, f"{tool} was not planned for a hostname"
        assert {status for status, _ in rows[tool]} == {"planned"}, (tool, rows[tool])
        assert {target for _, target in rows[tool]} == {"staging.example.internal"}


def test_cidr_only_gets_the_range_capable_tools(tmp_path: Path) -> None:
    rows = plan_rows(tmp_path, single_target_scope("10.0.0.0/24"))
    for tool in RANGE_TOOLS:
        assert {status for status, _ in rows[tool]} == {"planned"}, (tool, rows[tool])
    for tool in HOST_ONLY_TOOLS:
        assert {status for status, _ in rows[tool]} == {"skipped"}, (tool, rows[tool])


def test_a_bare_ip_is_a_host_not_a_range(tmp_path: Path) -> None:
    """The regression this guards: an address with no prefix is not a range."""
    rows = plan_rows(tmp_path, single_target_scope("203.0.113.9"))
    for tool in RANGE_TOOLS + HOST_ONLY_TOOLS:
        assert {status for status, _ in rows[tool]} == {"planned"}, (tool, rows[tool])
    assert {target for _, target in rows["tls-handshake"]} == {"203.0.113.9"}


def test_wildcard_pattern_is_skipped_for_every_tool(tmp_path: Path) -> None:
    rows = plan_rows(tmp_path, single_target_scope("*.lab.example.internal"))
    for tool, entries in rows.items():
        assert {status for status, _ in entries} == {"skipped"}, (tool, entries)


def test_cli_explains_skipped_targets(tmp_path: Path, capsys) -> None:
    path = tmp_path / "SCOPE.md"
    path.write_text(single_target_scope("10.0.0.0/24"), encoding="utf-8")
    out = tmp_path / "audit"
    assert cli.main(["--scope", str(path), "--out", str(out), "--yes",
                     "--category", "dns"]) == 0
    printed = capsys.readouterr().out
    assert "skipped dns-a" in printed
    assert "CIDR range" in printed


def test_cli_declining_confirmation_runs_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    path = tmp_path / "SCOPE.md"
    path.write_text(SCOPE_TEXT, encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "no thanks")
    assert cli.main(["--scope", str(path), "--out", str(tmp_path / "audit")]) == 2
    assert "not confirmed" in capsys.readouterr().err
    assert not (tmp_path / "audit" / "SECURITY_REPORT.md").exists()
