#!/usr/bin/env python3
"""Optional configurable text redaction filter for Universal Agent Message Bus.

Reads text from stdin (with `-`) or a file path, applies literal/regex replacements from
a JSON config file (via --config, $AGENT_BUS_REDACT_CONFIG, or <AGENT_BUS_DIR>/.redactions.json),
and writes the redacted text to stdout.

When no config file is present, passes input through unchanged (fail-open unless --require-config).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_common as common


RULE_DEFAULTS = {"pattern": "", "replacement": "[REDACTED]", "regex": False, "ignore_case": True}


def load_rules(config_path: Path) -> list[tuple[re.Pattern[str], str]]:
    """Raise ValueError for anything malformed. A misspelled key must not mean "nothing to hide"."""
    data = json.loads(config_path.read_text(encoding="utf-8"))
    raw_rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw_rules, list):
        raise ValueError('expected {"rules": [...]}, an empty list means no rules')
    compiled: list[tuple[re.Pattern[str], str]] = []
    for number, entry in enumerate(raw_rules, 1):
        # Never quote the rule itself, it names what has to stay private.
        if not isinstance(entry, dict) or set(entry) - set(RULE_DEFAULTS):
            raise ValueError(f"rule {number}: allowed keys are {', '.join(RULE_DEFAULTS)}")
        rule = {**RULE_DEFAULTS, **entry}
        for key, default in RULE_DEFAULTS.items():
            if type(rule[key]) is not type(default):
                raise ValueError(f"rule {number}: {key} must be a {type(default).__name__}")
        if not rule["pattern"]:
            raise ValueError(f"rule {number}: pattern is missing or empty")
        flags = re.IGNORECASE if rule["ignore_case"] else 0
        try:
            regex = re.compile(rule["pattern"] if rule["regex"] else re.escape(rule["pattern"]), flags)
        except re.error as exc:
            raise ValueError(f"rule {number}: invalid regular expression") from exc
        compiled.append((regex, rule["replacement"]))
    return compiled


def apply_redactions(text: str, rules: list[tuple[re.Pattern[str], str]]) -> str:
    out = text
    for regex, repl in rules:
        # Use a callable so Windows backslashes in literal replacements (e.g. C:\Users\<USER>)
        # are never interpreted as regex backreference escapes.
        out = regex.sub(lambda _m, r=repl: r, out)
    return out


def resolve_config_path(explicit: str | None, bus_dir: Path) -> Path | None:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_cfg = os.environ.get("AGENT_BUS_REDACT_CONFIG", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    local_cfg = bus_dir / ".redactions.json"
    return local_cfg if local_cfg.is_file() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configurable redaction filter for bus messages.")
    parser.add_argument("input", nargs="?", default="-", help="Input file path, or '-' for stdin")
    parser.add_argument("--config", default=None, help="Path to redactions JSON file")
    parser.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory for default .redactions.json")
    parser.add_argument("--require-config", action="store_true", help="Exit non-zero if no redaction config exists")
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    cfg = resolve_config_path(args.config, bus_dir)
    if cfg is None or not cfg.is_file():
        if args.require_config:
            print("bus-redact: required redaction config not found", file=sys.stderr)
            return 2
        rules: list[tuple[re.Pattern[str], str]] = []
    else:
        try:
            rules = load_rules(cfg)
        except ValueError as exc:
            print(f"bus-redact: invalid redaction config: {exc}", file=sys.stderr)
            return 2

    if args.input == "-":
        text = sys.stdin.buffer.read().decode("utf-8")
    else:
        text = Path(args.input).read_text(encoding="utf-8")

    redacted = apply_redactions(text, rules)
    sys.stdout.buffer.write(redacted.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
