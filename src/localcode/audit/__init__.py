"""Scope-checked security review: ``localcode audit``.

Modules:
  scope.py   parse and enforce the engagement scope (authorization + allow-list)
  tools.py   the fixed catalogue of detection-only tools
  runner.py  run one tool against one in-scope host, keeping the evidence
  report.py  findings and the Markdown report
  cli.py     the command line

Design rule: the scope is the only source of targets, every command is an argv
list (never a shell string), and a target is re-validated immediately before it
is used. There is no exploit runner and no brute force here by design; see
SECURITY-AUDIT.md for what this mode is and is not.
"""
from __future__ import annotations

from .cli import main

__all__ = ["main"]
