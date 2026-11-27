"""The tools an audit may run, and how each one is invoked.

Everything here is a stock, read-only detection tool. There is deliberately no
exploit runner, no credential attack and no brute force: the value of this mode
is evidence and triage, not intrusion.

Each tool declares the binaries it needs, the technique name the scope can
forbid, and a builder that turns a *validated* host into an argv list. Nothing
is ever passed through a shell.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from typing import Callable

from .scope import host_of

#: Categories the CLI accepts, in report order.
CATEGORIES = ("dns", "surface", "tls", "web", "vuln", "validation", "forensics")


@dataclass(frozen=True)
class Tool:
    """One external command an audit can run against one in-scope host."""

    key: str
    category: str
    requires: tuple[str, ...]
    build: Callable[[str], list[str]]
    technique: str
    description: str
    local: bool = False
    #: Whether the tool takes a CIDR/range (nmap does; dig, openssl and curl do not).
    accepts_range: bool = False

    def missing(self) -> tuple[str, ...]:
        """Binaries this tool needs that are not on PATH."""
        return tuple(name for name in self.requires if shutil.which(name) is None)


def _host(target: str) -> str:
    return host_of(target)


# -- builders ---------------------------------------------------------------

def _dig(host: str) -> list[str]:
    return ["dig", "+short", "A", _host(host)]


def _nmap_surface(host: str) -> list[str]:
    # -sV is version detection; -T3 keeps it polite; --top-ports keeps it short.
    return ["nmap", "-Pn", "-sV", "--top-ports", "1000", "-T3", _host(host)]


def _nmap_vuln(host: str) -> list[str]:
    # Detection scripts only: they match banners and versions, they do not exploit.
    return ["nmap", "-Pn", "-p", "1-1000", "--script", "vuln", "-T3", _host(host)]


def _openssl_tls(host: str) -> list[str]:
    return [
        "openssl", "s_client", "-connect", f"{_host(host)}:443",
        "-servername", _host(host), "-brief",
    ]


def _openssl_legacy(host: str) -> list[str]:
    # Read-only handshake: proves whether a deprecated protocol is still offered.
    return [
        "openssl", "s_client", "-tls1_2", "-connect", f"{_host(host)}:443",
        "-servername", _host(host), "-brief",
    ]


def _curl_headers(host: str) -> list[str]:
    return [
        "curl", "-sS", "-L", "--max-time", "20", "-D", "-", "-o", os.devnull,
        f"https://{_host(host)}/",
    ]


def _nuclei(host: str) -> list[str]:
    return [
        "nuclei", "-u", f"https://{_host(host)}",
        "-severity", "low,medium,high,critical",
        "-silent", "-no-color", "-stats=false",
    ]


TOOLS: tuple[Tool, ...] = (
    Tool("dns-a", "dns", ("dig",), _dig, "dns lookup", "A records for the target"),
    Tool("tls-handshake", "tls", ("openssl",), _openssl_tls, "tls handshake",
         "negotiated protocol, cipher and certificate"),
    Tool("tls-legacy", "validation", ("openssl",), _openssl_legacy, "tls handshake",
         "re-checks that only modern TLS is offered (read-only handshake)"),
    Tool("web-headers", "web", ("curl",), _curl_headers, "http headers",
         "response headers, for missing security headers"),
    Tool("nmap-surface", "surface", ("nmap",), _nmap_surface, "port scan",
         "open TCP services and versions on the top 1000 ports", accepts_range=True),
    Tool("nmap-vuln", "vuln", ("nmap",), _nmap_vuln, "vulnerability scan",
         "nmap 'vuln' detection scripts (banner/version matching only)", accepts_range=True),
    Tool("nuclei", "vuln", ("nuclei",), _nuclei, "vulnerability scan",
         "published nuclei detection templates"),
)

#: Local evidence sources. No network, no target: these read this machine's logs.
FORENSIC_SOURCES: tuple[dict[str, object], ...] = (
    {
        "key": "auth-log",
        "category": "forensics",
        "technique": "log review",
        "description": "failed and accepted logins from the local auth log",
        "paths": ("/var/log/auth.log", "/var/log/secure"),
        "requires": (),
    },
    {
        "key": "journal-ssh",
        "category": "forensics",
        "technique": "log review",
        "description": "recent ssh unit messages from systemd-journald",
        "argv": ["journalctl", "-u", "ssh", "-u", "sshd", "-n", "300", "--no-pager"],
        "requires": ("journalctl",),
    },
)


def select(categories: list[str] | None) -> tuple[Tool, ...]:
    """Tools for the requested categories (all of them when none is given)."""
    if not categories:
        return TOOLS
    wanted = {category.lower() for category in categories}
    unknown = wanted.difference(CATEGORIES)
    if unknown:
        raise ValueError(f"unknown category: {', '.join(sorted(unknown))}")
    return tuple(tool for tool in TOOLS if tool.category in wanted or (tool.local and "forensics" in wanted))


def planned(tools: tuple[Tool, ...]) -> list[tuple[Tool, tuple[str, ...]]]:
    """Pair each tool with the binaries it is missing (empty tuple = ready)."""
    return [(tool, tool.missing()) for tool in tools]
