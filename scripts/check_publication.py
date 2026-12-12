"""Check the tracked public export without printing possible secret values."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 10 * 1024 * 1024
VISUAL_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf"}
BLOCKED_PARTS = {"venv", ".venv", "__pycache__", "raw_data", "backups", ".idea", ".vscode", "outputs", "EIPs", "ercs"}
SECRET_PATTERNS = {
    "GitHub credential": re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    "AWS access key": re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "API secret": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"),
    "credential URL": re.compile(r"https?://[^\s/:@]+:[^\s/@]+@"),
}
MACHINE_PATH = re.compile(r"(?:[A-Za-z]:[\\/]Users[\\/]|/Users/|/home/)[A-Za-z0-9_.-]+")


def main() -> None:
    output = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    paths = [Path(item.decode("utf-8")) for item in output.split(b"\0") if item]
    if not paths:
        raise SystemExit("No tracked files. Stage the curated export before running this check.")
    issues = []
    manifest = json.loads((ROOT / "docs/figures/manifest.json").read_text(encoding="utf-8"))
    allowed_visuals = {"docs/dissertation.pdf"} | {"docs/figures/" + item["file"] for item in manifest["figures"]}
    total = 0
    for relative in paths:
        posix = relative.as_posix()
        path = ROOT / relative
        data = path.read_bytes()
        total += len(data)
        if any(part in BLOCKED_PARTS or part.startswith("analysis_outputs") for part in relative.parts):
            issues.append(f"Excluded directory tracked: {posix}")
        if relative.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pyc", ".pem", ".key"}:
            issues.append(f"Data/binary/credential artifact tracked: {posix}")
        if relative.name.startswith(".env") and relative.name != ".env.example":
            issues.append(f"Local environment file tracked: {posix}")
        if len(data) > MAX_FILE_BYTES:
            issues.append(f"File exceeds 10 MiB: {posix}")
        if relative.suffix.lower() in VISUAL_EXTENSIONS and posix not in allowed_visuals:
            issues.append(f"Visual asset absent from dissertation allowlist: {posix}")
        if relative.suffix.lower() not in VISUAL_EXTENSIONS:
            try:
                content = data.decode("utf-8")
            except UnicodeDecodeError:
                issues.append(f"Unexpected binary file: {posix}")
                continue
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(content):
                    issues.append(f"Possible {label}: {posix}")
            if MACHINE_PATH.search(content):
                issues.append(f"Machine-specific user path: {posix}")
    expected_hashes = {"docs/dissertation.pdf": manifest["source_sha256"]}
    expected_hashes.update({"docs/figures/" + item["file"]: item["sha256"] for item in manifest["figures"]})
    tracked = {p.as_posix() for p in paths}
    for name, expected in expected_hashes.items():
        if name not in tracked:
            issues.append(f"Required dissertation artifact not tracked: {name}")
        elif hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
            issues.append(f"Dissertation artifact hash mismatch: {name}")
    if issues:
        raise SystemExit("Publication check failed:\n" + "\n".join(issues))
    print(f"Publication check passed: {len(paths)} tracked files, {total:,} bytes, 4 approved dissertation figures.")


if __name__ == "__main__":
    main()
