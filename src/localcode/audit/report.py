"""Turn raw tool output into findings a person can act on.

The extraction is deliberately conservative: each finding names the evidence it
came from and the artifact that holds the full output, so nothing here asks to
be believed on its own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .runner import RunResult
from .scope import Scope

#: Ports that are worth a human look when they answer on a network service.
RISKY_PORTS = {
    21: "FTP (plaintext credentials)",
    23: "Telnet (plaintext)",
    25: "SMTP (relay/abuse risk)",
    111: "rpcbind",
    135: "MS RPC",
    139: "NetBIOS",
    445: "SMB",
    1433: "MSSQL",
    1521: "Oracle",
    2049: "NFS",
    3306: "MySQL",
    3389: "RDP",
    5432: "PostgreSQL",
    5900: "VNC",
    6379: "Redis",
    9200: "Elasticsearch",
    11211: "memcached",
    27017: "MongoDB",
}

#: Response headers whose absence is a common, cheap finding.
SECURITY_HEADERS = (
    "strict-transport-security",
    "content-security-policy",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
)

_PORT_LINE = re.compile(r"^(\d{1,5})/tcp\s+open\s+(\S+)(?:\s+(.*))?$")
_EXPIRY = re.compile(r"notAfter=(.+)")


@dataclass(frozen=True)
class Finding:
    severity: str  # high | medium | low | info
    title: str
    target: str
    detail: str
    tool: str
    artifact: str = ""


def _lines(result: RunResult) -> list[str]:
    return [line.strip() for line in result.output.splitlines() if line.strip()]


def findings_for(result: RunResult) -> list[Finding]:
    """Extract findings from one tool's output.

    Only successful runs produce findings. A failed run (connection refused, DNS
    failure, timeout) has no evidence to interpret, and treating its empty output
    as "all headers missing" would invent problems that do not exist. The raw
    output is still kept on disk for the reader.
    """
    if result.status != "ok" or not result.output:
        return []
    if result.tool in {"nmap-surface", "nmap-vuln"}:
        return _nmap(result)
    if result.tool == "web-headers":
        return _headers(result)
    if result.tool in {"tls-handshake", "tls-legacy"}:
        return _tls(result)
    if result.tool == "nuclei":
        return _nuclei(result)
    if result.tool in {"auth-log", "journal-ssh"}:
        return _logins(result)
    if result.tool == "dns-a":
        return _dns(result)
    return []


def _nmap(result: RunResult) -> list[Finding]:
    found: list[Finding] = []
    for line in _lines(result):
        match = _PORT_LINE.match(line)
        if not match:
            if "VULNERABLE" in line.upper():
                found.append(Finding(
                    "high", "A vuln-detection script matched", result.target,
                    line, result.tool, result.artifact,
                ))
            continue
        port = int(match.group(1))
        service = match.group(2)
        version = (match.group(3) or "").strip()
        note = RISKY_PORTS.get(port)
        if note:
            found.append(Finding(
                "medium", f"Exposed service on {port}/tcp ({note})", result.target,
                f"{service} {version}".strip(), result.tool, result.artifact,
            ))
        else:
            found.append(Finding(
                "info", f"Open port {port}/tcp", result.target,
                f"{service} {version}".strip(), result.tool, result.artifact,
            ))
    return found


def _headers(result: RunResult) -> list[Finding]:
    text = result.output.lower()
    if "http/" not in text:
        # Not an HTTP response (curl often exits 0 on a redirect chain that ends
        # nowhere useful): nothing to conclude about headers.
        return []
    present = {header for header in SECURITY_HEADERS if f"\n{header}:" in "\n" + text}
    found = [
        Finding("low", f"Missing security header: {header}", result.target,
                "not present in the response headers", result.tool, result.artifact)
        for header in SECURITY_HEADERS
        if header not in present
    ]
    if re.search(r"^server:\s*\S+", text, re.M) and "server:" in text:
        found.append(Finding(
            "info", "Server banner is exposed", result.target,
            "the Server header names the software and version", result.tool, result.artifact,
        ))
    return found


def _tls(result: RunResult) -> list[Finding]:
    found: list[Finding] = []
    text = result.output
    protocol = re.search(r"Protocol version:\s*(\S+)", text)
    if protocol and protocol.group(1) in {"TLSv1", "TLSv1.1", "SSLv3", "SSLv2"}:
        found.append(Finding(
            "high", f"Deprecated TLS version offered ({protocol.group(1)})", result.target,
            protocol.group(0), result.tool, result.artifact,
        ))
    weak = re.search(r"Cipher is\s+(\S+)|Ciphers common between both SSL endpoints:\s*(\S+)", text)
    if weak:
        suite = weak.group(1) or weak.group(2) or ""
        if any(token in suite for token in ("RC4", "3DES", "DES", "NULL", "EXPORT", "MD5")):
            found.append(Finding(
                "high", f"Weak cipher suite ({suite})", result.target,
                "the handshake completed with a suite considered broken",
                result.tool, result.artifact,
            ))
    expiry = _EXPIRY.search(text)
    if expiry:
        stamp = expiry.group(1).strip()
        try:
            expires = datetime.strptime(stamp, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
        except ValueError:
            expires = None
        if expires is not None:
            days = (expires - datetime.now(timezone.utc)).days
            if days < 0:
                found.append(Finding("high", "Certificate has expired", result.target,
                                     stamp, result.tool, result.artifact))
            elif days < 21:
                found.append(Finding("medium", f"Certificate expires in {days} days",
                                     result.target, stamp, result.tool, result.artifact))
    if not found and protocol:
        found.append(Finding("info", "TLS handshake succeeded", result.target,
                             protocol.group(0), result.tool, result.artifact))
    return found


def _nuclei(result: RunResult) -> list[Finding]:
    found: list[Finding] = []
    for line in _lines(result):
        if not line.startswith("["):
            continue
        severity = "high" if any(word in line.lower() for word in ("critical", "high")) else "medium"
        found.append(Finding(severity, "Nuclei template matched", result.target,
                             line[:300], result.tool, result.artifact))
    return found


def _dns(result: RunResult) -> list[Finding]:
    addresses = [line for line in _lines(result) if re.fullmatch(r"[0-9a-fA-F.:]+", line)]
    if not addresses:
        return [Finding("low", "No A record resolved", result.target,
                        "the name did not resolve", result.tool, result.artifact)]
    return [Finding("info", "Resolves to " + ", ".join(addresses[:4]), result.target,
                    "A records", result.tool, result.artifact)]


def _logins(result: RunResult) -> list[Finding]:
    failed = sum(1 for line in _lines(result) if "Failed password" in line
                 or "authentication failure" in line.lower())
    accepted = sum(1 for line in _lines(result) if "Accepted " in line)
    found: list[Finding] = []
    if failed:
        severity = "high" if failed >= 25 else "medium" if failed >= 5 else "low"
        found.append(Finding(severity, f"{failed} failed authentication attempts",
                             "localhost", "counted in the reviewed log window",
                             result.tool, result.artifact))
    if accepted:
        found.append(Finding("info", f"{accepted} accepted logins", "localhost",
                             "review that each one is expected", result.tool, result.artifact))
    return found


def all_findings(results: list[RunResult]) -> list[Finding]:
    """Every finding, with the severe ones first."""
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    collected: list[Finding] = []
    for result in results:
        collected.extend(findings_for(result))
    return sorted(collected, key=lambda finding: order.get(finding.severity, 9))


def recommendations(results: list[RunResult]) -> list[str]:
    """Defensive next steps derived from what the tools actually saw."""
    tips: list[str] = []
    text = "\n".join(result.output for result in results).lower()
    if any(f"open {port}/tcp" in text for port in RISKY_PORTS):
        tips.append("Close or firewall services that do not need to be reachable; "
                    "bind admin interfaces to localhost or a management network.")
    if "missing security header: strict-transport-security" in " ".join(
            finding.title.lower() for finding in all_findings(results)):
        tips.append("Add HSTS (with a tested max-age) and the other security headers "
                    "at the reverse proxy rather than in the application.")
    if "deprecated tls version" in " ".join(f.title.lower() for f in all_findings(results)):
        tips.append("Disable TLS 1.0/1.1 and weak cipher suites; keep TLS 1.2+ with "
                    "ECDHE suites and enable OCSP stapling.")
    if any(result.tool in {"auth-log", "journal-ssh"} and result.status == "ok" for result in results):
        tips.append("Enable key-only SSH authentication, rate-limit or fail2ban the "
                    "exposed port, and alert on failures that exceed the normal rate.")
    if not tips:
        tips.append("Nothing urgent surfaced in this pass; re-run after any change to "
                    "exposure, and treat a clean scan as a snapshot, not a guarantee.")
    return tips


def write_report(
    scope: Scope,
    results: list[RunResult],
    out_path: Path | str,
    *,
    generated: datetime | None = None,
    platform_name: str = "",
) -> Path:
    """Write the Markdown report and return its path."""
    moment = generated or datetime.now(timezone.utc)
    findings = all_findings(results)
    counts = {severity: sum(1 for f in findings if f.severity == severity)
              for severity in ("high", "medium", "low", "info")}

    lines: list[str] = [
        "# Security audit report",
        "",
        f"- Generated: {moment.strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Scope file: `{scope.source}`",
        f"- Authorized by: {scope.authorized_by}",
    ]
    if scope.authorization_reference:
        lines.append(f"- Authorization reference: {scope.authorization_reference}")
    if scope.window:
        lines.append(f"- Authorized window: {scope.window[0]:%Y-%m-%d %H:%M} → "
                     f"{scope.window[1]:%Y-%m-%d %H:%M} UTC")
    lines.append(f"- Targets: {', '.join(scope.targets)}")
    if platform_name:
        lines.append(f"- Platform: {platform_name}")
    lines += [
        "",
        "## Summary",
        "",
        f"{counts['high']} high, {counts['medium']} medium, "
        f"{counts['low']} low, {counts['info']} informational findings "
        f"from {sum(1 for r in results if r.ran)} tool runs.",
        "",
        "| Severity | Finding | Target | Tool |",
        "| --- | --- | --- | --- |",
    ]
    if findings:
        lines += [
            f"| {f.severity} | {f.title} | `{f.target}` | `{f.tool}` |" for f in findings
        ]
    else:
        lines.append("| - | no findings extracted | - | - |")

    lines += ["", "## Recommended defensive actions", ""]
    lines += [f"{index}. {tip}" for index, tip in enumerate(recommendations(results), 1)]

    lines += ["", "## Tool runs", ""]
    for result in results:
        lines.append(f"### `{result.tool}` — {result.target}")
        lines.append("")
        lines.append(f"- status: **{result.status}**" + (f" ({result.detail})" if result.detail else ""))
        if result.seconds:
            lines.append(f"- duration: {result.seconds:g}s")
        if result.argv:
            lines.append(f"- command: `{' '.join(result.argv)}`")
        if result.artifact:
            lines.append(f"- raw output: `{result.artifact}`")
        lines.append("")

    lines += [
        "## Method and limits",
        "",
        "The tools in this run are detection-only: version and banner matching, "
        "header and TLS inspection, log review. No exploit was executed, no "
        "credential was attacked, and nothing was left running on a target. A clean "
        "result means these specific checks found nothing, not that the system is secure.",
        "",
    ]

    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
