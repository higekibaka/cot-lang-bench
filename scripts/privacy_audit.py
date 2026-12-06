#!/usr/bin/env python3
"""
Zero-tolerance privacy, secret, and local-environment leakage scanner for cot-lang-bench.

Scans every text file in the repository using generic structural rules (zero hardcoded
personal literals inside this script) for:
  1. API keys, OAuth/GitHub tokens, Bearer headers, private keys, credential file reads
  2. Host-specific absolute paths (Windows drive paths, /Users/, /home/), registry reads
  3. Localhost proxy URLs, private LAN IPs, personal emails, mobile phone numbers

Optional: pass --extra-regex "<pattern>" (repeatable) to test custom local blocklists.
Exits with code 0 ONLY if 0 findings are detected across the entire repository.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SELF_PATH = Path(__file__).resolve()

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv"}
BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".ico", ".pyc", ".woff", ".woff2", ".ttf"}

RULES: list[tuple[str, re.Pattern[str]]] = [
    # 1. Secrets, API keys & credential stores
    ("API key literal (sk-...)", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("GitHub token literal", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("Bearer token literal", re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}")),
    ("Private key block", re.compile(r"BEGIN\s+[A-Z0-9 ]*PRIVATE KEY")),
    ("Credentials file reference", re.compile(r"credentials\.(?:ya?ml|json)", re.I)),
    ("Home-dir hidden config path", re.compile(r"(?:~|%USERPROFILE%|USERPROFILE)[/\\]\.[A-Za-z0-9_-]+", re.I)),
    ("Windows registry lookup", re.compile(r"\bwinreg\b")),
    # 2. Local machine absolute paths & loopback proxy URLs
    ("Windows user profile path", re.compile(r"[A-Za-z]:[/\\]Users[/\\][^\s\"'<>]+", re.I)),
    ("Non-system Windows drive path", re.compile(r"(?<![A-Za-z0-9_])[D-Z]:[/\\][A-Za-z0-9_.-]+")),
    ("macOS/Linux personal home path", re.compile(r"(?:/Users/|/home/)[A-Za-z0-9._-]+/")),
    ("Loopback proxy/service URL", re.compile(r"https?://(?:127\.0\.0\.1|localhost):\d{2,5}\b", re.I)),
    # 3. Personal contact & private network addresses
    ("Personal email address", re.compile(r"[A-Za-z0-9._%+-]+@(?:gmail\.com|qq\.com|163\.com|126\.com|outlook\.com|icloud\.com)", re.I)),
    ("Chinese mobile phone number", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
]


def iter_text_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in SKIP_DIRS]
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if p.resolve() == SELF_PATH:
                continue
            if p.suffix.lower() in BINARY_EXTS:
                continue
            yield p


def main() -> None:
    parser = argparse.ArgumentParser(description="Zero-tolerance privacy & secret leakage audit.")
    parser.add_argument("--extra-regex", action="append", default=[], help="Additional regex pattern(s) to forbid")
    args = parser.parse_args()

    active_rules = list(RULES)
    for idx, pat in enumerate(args.extra_regex, 1):
        active_rules.append((f"Extra rule #{idx}", re.compile(pat, re.I)))

    findings: list[tuple[str, int, str, str]] = []
    scanned = 0

    for path in iter_text_files(REPO_ROOT):
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            text = path.read_text("utf-8")
        except UnicodeDecodeError:
            text = path.read_text("utf-8", errors="replace")
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for rule_name, rx in active_rules:
                m = rx.search(line)
                if m:
                    snippet = line.strip()[:140]
                    findings.append((rel, lineno, rule_name, f"match={m.group(0)!r} | {snippet}"))

    print(f"Privacy audit scanned {scanned} text files in {REPO_ROOT.name}/")
    if findings:
        print(f"[FAIL] Found {len(findings)} privacy/secret violation(s):", file=sys.stderr)
        for rel, lineno, rule_name, detail in findings:
            print(f"  - {rel}:{lineno} [{rule_name}] {detail}", file=sys.stderr)
        sys.exit(1)

    print("[PASS] 0 privacy/secret violations detected across all files.")


if __name__ == "__main__":
    main()
