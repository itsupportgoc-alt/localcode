"""Engagement scope: the only thing that decides what an audit may touch.

An audit runs real tools against real hosts, so the scope file is both the
authorization record and the allow-list. Every target is re-checked against it
immediately before a command runs, which means a typo, a pasted command or the
model's own idea of an interesting host can never widen the blast radius.
Anything missing or malformed fails closed.

The file is Markdown, because a person has to write and sign it. See
SECURITY-AUDIT.md for the template.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

#: Longest a field label may be before it is treated as prose rather than a key.
_MAX_LABEL = 40

#: Field labels recognised in a scope file, mapped to the attribute they fill.
_FIELDS = {
    "authorized by": "authorized_by",
    "authorised by": "authorized_by",
    "authorization": "authorized_by",
    "authorization reference": "authorization_reference",
    "authorisation reference": "authorization_reference",
    "window": "window",
    "report to": "report_to",
    "targets": "targets",
    "excluded": "excluded",
    "allowed techniques": "allowed",
    "forbidden": "forbidden",
}

_LIST_FIELDS = {"targets", "excluded", "allowed", "forbidden"}

#: Longest alias first, so "authorization reference" never matches "authorization".
_ALIASES = sorted(_FIELDS, key=len, reverse=True)

_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")


class ScopeError(ValueError):
    """The scope is missing, incomplete, or the request falls outside it."""


#: Entry types, resolved once when the scope is parsed.
KIND_HOST = "host"          # one concrete host or URL: every tool applies
KIND_RANGE = "range"        # a CIDR: only tools that accept a range apply
KIND_WILDCARD = "wildcard"  # a *.example.test pattern: not a target on its own


@dataclass(frozen=True)
class ScopeTarget:
    """One entry from the scope's target list, with its type already decided.

    Callers must branch on :attr:`kind` rather than inspect the string: a bare
    IP such as ``10.0.0.1`` is a host, while ``10.0.0.0/24`` is a range, and a
    slash-only test would misclassify both directions.
    """

    entry: str  # as written in the scope file
    host: str   # host form: URLs and ports stripped, a CIDR left as written
    kind: str   # KIND_HOST | KIND_RANGE | KIND_WILDCARD


@dataclass(frozen=True)
class Scope:
    """A parsed, validated engagement scope."""

    source: Path
    authorized_by: str
    targets: tuple[str, ...]
    allowed: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    window: tuple[datetime, datetime] | None = None
    report_to: str = ""
    authorization_reference: str = ""
    #: Filled from ``targets`` when omitted, so a Scope built by hand still types
    #: its entries the same way a parsed one does.
    target_entries: tuple[ScopeTarget, ...] = ()

    def __post_init__(self) -> None:
        if not self.target_entries:
            object.__setattr__(
                self, "target_entries",
                tuple(ScopeTarget(entry, host_of(entry), entry_kind(entry))
                      for entry in self.targets),
            )

    def resolved_targets(self) -> tuple[ScopeTarget, ...]:
        """Every declared target, validated, deduplicated, with its type attached."""
        checked: list[ScopeTarget] = []
        seen: set[str] = set()
        for target in self.target_entries:
            host = self.require_target(target.entry)
            if host in seen:
                continue
            seen.add(host)
            checked.append(ScopeTarget(target.entry, host, target.kind))
        return tuple(checked)

    # -- authorization -----------------------------------------------------
    def assert_authorized(self) -> None:
        """Fail closed unless the file records who authorized this work."""
        if not self.authorized_by.strip():
            raise ScopeError(
                "the scope has no 'Authorized by' line, so there is nothing to show that "
                "this testing is authorized"
            )
        if not self.targets:
            raise ScopeError("the scope lists no targets, so there is nothing to test")

    def require_window(self, now: datetime | None = None) -> None:
        """Refuse to work outside the declared window (UTC; open if absent)."""
        if self.window is None:
            return
        moment = now or datetime.now(timezone.utc)
        start, end = self.window
        if moment < start or moment > end:
            raise ScopeError(
                f"this is outside the authorized window "
                f"({_stamp(start)} → {_stamp(end)}); nothing was run"
            )

    # -- targets -----------------------------------------------------------
    def require_target(self, target: str) -> str:
        """Return the host for a requested target, or raise if it is not in scope."""
        host = host_of(target)
        if not host:
            raise ScopeError(f"cannot read a host from {target!r}")
        if self.allows(target) or self.allows(host):
            return host
        raise ScopeError(
            f"{host} is not in scope. Allowed: {', '.join(self.targets)}"
        )

    def allows(self, target: str) -> bool:
        """Whether a host (or URL/IP/range) is inside the scope's allow-list."""
        host = host_of(target)
        if not host:
            return False
        plain = _plain(target)
        if any(_plain(entry) == plain for entry in self.excluded):
            return False
        # A range written in the scope is itself a target: nmap takes CIDRs.
        if any(_plain(entry) == plain for entry in self.targets):
            return True
        if any(_entry_matches(entry, host) for entry in self.excluded):
            return False
        return any(_entry_matches(entry, host) for entry in self.targets)

    # -- techniques --------------------------------------------------------
    def require_technique(self, technique: str) -> None:
        """Refuse a technique the engagement explicitly forbids."""
        lowered = technique.lower()
        for entry in self.forbidden:
            if entry.lower() in lowered or lowered in entry.lower():
                raise ScopeError(
                    f"technique {technique!r} is forbidden by the scope ({entry})"
                )

    # -- presentation ------------------------------------------------------
    def summary(self) -> str:
        lines = [
            f"scope file:      {self.source}",
            f"authorized by:   {self.authorized_by}",
        ]
        if self.authorization_reference:
            lines.append(f"reference:       {self.authorization_reference}")
        if self.window:
            lines.append(f"window (UTC):    {_stamp(self.window[0])} → {_stamp(self.window[1])}")
        lines.append(f"targets ({len(self.targets)}):")
        lines += [f"  - {entry}" for entry in self.targets]
        if self.excluded:
            lines.append("excluded:")
            lines += [f"  - {entry}" for entry in self.excluded]
        if self.forbidden:
            lines.append(f"forbidden:       {', '.join(self.forbidden)}")
        if self.report_to:
            lines.append(f"report to:       {self.report_to}")
        return "\n".join(lines)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")


def entry_kind(entry: str) -> str:
    """Classify one scope entry as a host, a CIDR range or a wildcard pattern.

    A bare IP address is a host (``ip_network`` would happily read it as /32);
    only an entry that carries a prefix length and parses as a network is a
    range.
    """
    text = _plain(entry)
    if not text:
        return KIND_HOST
    if text.startswith("*."):
        return KIND_WILDCARD
    if "/" in text:
        try:
            ipaddress.ip_network(text, strict=False)
        except ValueError:
            return KIND_HOST
        return KIND_RANGE
    return KIND_HOST


def _plain(entry: str) -> str:
    """An entry without the quoting a person may have copied into the file."""
    return entry.strip().strip("`\"'").lower()


def host_of(entry: str) -> str:
    """The host part of a URL, ``host:port`` pair, CIDR or bare hostname."""
    text = _plain(entry) if entry else ""
    if not text:
        return ""
    if "://" in text:
        try:
            return (urlsplit(text).hostname or "").lower()
        except ValueError:
            return ""
    if text.startswith("["):                     # [::1]:443
        end = text.find("]")
        return text[1:end].lower() if end > 0 else ""
    if text.count(":") == 1:                     # host:port, never IPv6
        head, _, tail = text.partition(":")
        if tail.isdigit():
            return head.lower()
    return text.lower()


def _entry_matches(entry: str, host: str) -> bool:
    """Whether one scope entry covers ``host`` (CIDR, wildcard, or exact)."""
    candidate = _plain(entry)
    if not candidate:
        return False
    if candidate.startswith("*."):
        suffix = candidate[2:].lower()
        return host == suffix or host.endswith("." + suffix)
    if "/" in candidate:
        try:
            network = ipaddress.ip_network(candidate, strict=False)
        except ValueError:
            return False
        try:
            return ipaddress.ip_address(host) in network
        except ValueError:
            return False
    return host_of(candidate) == host


def _typed_targets(targets: tuple[str, ...]) -> tuple[ScopeTarget, ...]:
    """Type every target once, at parse time."""
    return tuple(ScopeTarget(entry, host_of(entry), entry_kind(entry)) for entry in targets)


def _parse_moment(text: str) -> datetime:
    cleaned = text.strip().strip("`").replace("Z", "").replace("UTC", "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ScopeError(f"cannot read a date/time from {text!r} (use YYYY-MM-DD HH:MM, UTC)")


def _parse_window(value: str) -> tuple[datetime, datetime] | None:
    text = value.strip()
    if not text:
        return None
    for separator in ("→", "->", "..", " to "):
        if separator in text:
            first, _, second = text.partition(separator)
            return _parse_moment(first), _parse_moment(second)
    raise ScopeError(f"cannot read a window from {value!r} (use 'start → end')")


def parse_scope(text: str, source: Path | str = "SCOPE.md") -> Scope:
    """Parse a scope document. Unknown sections are ignored; missing ones fail."""
    fields: dict[str, object] = {name: [] for name in _LIST_FIELDS}
    current: str | None = None

    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            current = None if current in _LIST_FIELDS else current
            continue
        if stripped.startswith("#"):
            continue

        bullet = _BULLET.match(line)
        if bullet and current in _LIST_FIELDS:
            fields.setdefault(current, [])
            fields[current].append(bullet.group(1))  # type: ignore[union-attr]
            continue

        if not bullet and ":" in stripped and len(stripped.split(":", 1)[0]) <= _MAX_LABEL:
            label, _, value = stripped.partition(":")
            key = label.strip().lower()
            target = _FIELDS.get(key)
            if target is None:
                target = next((_FIELDS[a] for a in _ALIASES if key.startswith(a)), None)
            if target is None:
                current = None
                continue
            current = target
            if target in _LIST_FIELDS:
                # "Forbidden: brute force, denial of service" is legal and common.
                inline = [part.strip() for part in value.split(",") if part.strip()]
                fields[target] = inline
            else:
                fields[target] = value.strip()

    targets = tuple(t for t in fields.get("targets", []) if t.strip())  # type: ignore[union-attr]
    scope = Scope(
        source=Path(source),
        authorized_by=str(fields.get("authorized_by") or "").strip(),
        targets=targets,
        allowed=tuple(fields.get("allowed", [])),  # type: ignore[arg-type]
        forbidden=tuple(fields.get("forbidden", [])),  # type: ignore[arg-type]
        excluded=tuple(fields.get("excluded", [])),  # type: ignore[arg-type]
        window=_parse_window(str(fields.get("window") or "")),
        report_to=str(fields.get("report_to") or "").strip(),
        authorization_reference=str(fields.get("authorization_reference") or "").strip(),
        target_entries=_typed_targets(targets),
    )
    scope.assert_authorized()
    return scope


def load_scope(path: Path | str) -> Scope:
    """Read and validate a scope file, with a message naming the file on failure."""
    file = Path(path).expanduser()
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ScopeError(f"cannot read the scope file {file}: {exc}") from exc
    try:
        return parse_scope(text, file)
    except ScopeError as exc:
        raise ScopeError(f"{file}: {exc}") from exc
