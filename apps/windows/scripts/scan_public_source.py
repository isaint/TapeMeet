"""Scan public source and staged payload text without printing matched values."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess

PRIVATE = re.compile(
    r"One[D]rive-|Library/Cloud[S]torage/|"
    r"(?:/[U]sers/|C:\\\\[U]sers\\\\|C:/[U]sers/)"
    r"(?!(?:<|your|user|runner|example|demo|alice|bob|placeholder|admin|me|al)(?:[/\\\"\'\s]|$))"
    r"[A-Za-z0-9._-]+[/\\]",
    re.IGNORECASE,
)
MICROSOFT = re.compile(r"(?:[\w.+-]+@(?:[\w.-]+[.])?microsoft[.]com)", re.IGNORECASE)
AUTH = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9_.-]{24,}|"
    r"(?:api[_-]?key|password|secret|token)\s*[=:]\s*[\"']([A-Za-z0-9_./+-]{24,})[\"']|"
    r"\b(?:sk-[A-Za-z0-9_-]{24,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,})\b)",
    re.IGNORECASE,
)
EXTRA_PRIVATE_RAW = os.environ.get("TAPEMEET_PRIVATE_PATTERNS", "").strip()
EXTRA_PRIVATE = re.compile(EXTRA_PRIVATE_RAW, re.IGNORECASE) if EXTRA_PRIVATE_RAW else None
TEST_VECTOR_MARKER = "public-scan: " + "deterministic-test-vector"
TEXT_SUFFIXES = {
    ".py", ".cs", ".swift", ".kt", ".kts", ".gradle", ".properties",
    ".plist", ".pro", ".md", ".json", ".toml", ".ps1", ".sh",
    ".yml", ".yaml", ".iss", ".txt", ".html", ".xml", ".lock",
}


def scan_head_commit_email(root: pathlib.Path) -> list[dict]:
    proc = subprocess.run(
        ["git", "log", "-1", "--format=%ae%n%ce"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    findings: list[dict] = []
    for idx, line in enumerate(proc.stdout.splitlines(), 1):
        if MICROSOFT.search(line):
            findings.append({"file": "HEAD:commit-email", "line": idx, "category": "business-email"})
    return findings


def scan(root: pathlib.Path, *, staged: bool = False) -> dict:
    if staged:
        files = [p for p in root.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES]
    else:
        result = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root, check=True, capture_output=True, text=True)
        files = [root / name for name in result.stdout.splitlines() if pathlib.Path(name).suffix in TEXT_SUFFIXES]
    findings = []
    scanned = 0
    for path in files:
        relative = path.relative_to(root).as_posix()
        # The owner's task brief contains local delivery paths and literal scan terms.
        # It is not product source and must never be included in the installer payload.
        if not staged and (relative == "AIME-BRIEF.md" or relative.startswith(".claude/")):
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        scanned += 1
        for line_number, line in enumerate(text.splitlines(), 1):
            credential_line = re.sub(r"\{\{[A-Za-z0-9_]+\}\}", "<redacted-placeholder>", line)
            credential_line = credential_line.replace("TOTALLY-SECRET-TRANSCRIPT-MARKER", "<synthetic-test-marker>").replace("SUPER-SECRET-PAYLOAD-VALUE", "<synthetic-test-marker>")
            # Values a test derives from fixed, published private keys (e.g. the
            # BLE pairing vectors from key 0x11…11) are not credentials. The marker
            # must sit on the same line, so every exemption is visible in review.
            if TEST_VECTOR_MARKER in line:
                credential_line = ""
            rules: list[tuple[str, re.Pattern[str]]] = [
                ("private-identifier", PRIVATE),
                ("business-email", MICROSOFT),
                ("credential-like-literal", AUTH),
            ]
            if EXTRA_PRIVATE is not None:
                rules.append(("private-identifier", EXTRA_PRIVATE))
            for category, expression in rules:
                candidate = credential_line if category == "credential-like-literal" else line
                if expression.search(candidate):
                    findings.append({"file": relative, "line": line_number, "category": category})
    return {"scanned_files": scanned, "findings": findings, "finding_count": len(findings)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=pathlib.Path)
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("--check-head-email", action="store_true")
    args = parser.parse_args()
    resolved = args.root.resolve()
    result = scan(resolved, staged=args.staged)
    if args.check_head_email:
        email_findings = scan_head_commit_email(resolved)
        if email_findings:
            result["findings"].extend(email_findings)
            result["finding_count"] = len(result["findings"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
