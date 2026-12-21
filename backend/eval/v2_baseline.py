"""Recreate the pre-study application in a NEW directory; no checkout or credential copy."""

import json
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "docs/finoracle-study/v2"


def restore(dest: Path):
    manifest = json.loads((LAB / "baseline.json").read_text())
    commit = manifest["commit"]
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ValueError("invalid baseline revision")
    if subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=ROOT
    ).returncode:
        raise ValueError(f"missing baseline commit {commit}; use a clone with history")
    entries = manifest["files"]
    for entry in entries:
        if sha256((ROOT / entry["file"]).read_bytes()).hexdigest() != entry["after"]:
            raise ValueError(f"changed study input: {entry['file']}")
    if ROOT == dest or ROOT in dest.parents:
        raise ValueError("use a fresh directory outside the repository")
    dest.mkdir(parents=True, exist_ok=False)
    skip = {e["file"] for e in entries}
    # Only sources, offline fixtures, test modules, and the frontend build inputs.
    # Never copy .env, local databases, caches or the live experiment entrypoint.
    patterns = [
        "backend/app/**/*.py",
        "backend/tests/**/*.py",
        "backend/pyproject.toml",
        "backend/dsh/bridge*.mjs",
        "backend/eval/finoracle_pareto.jsonl",
        "backend/eval/questions.jsonl",
        "backend/eval/study_panel.py",
        "backend/eval/study_audit.py",
        "backend/eval/study_match_rules.py",
        "backend/eval/v2_replay*.py",
        "backend/eval/v2_replay_ui.mjs",
        "backend/eval/v2_live_replay.py",
        "frontend/package.json",
        "frontend/index.html",
        "frontend/tsconfig*.json",
        "frontend/study/*.ts",
        "frontend/study/*.json",
        "frontend/src/**/*",
        "frontend/public/**/*",
        "docs/finoracle-study/perf-min.json",
    ]
    for pattern in patterns:
        for src in ROOT.glob(pattern):
            rel = src.relative_to(ROOT)
            if (
                not src.is_file()
                or str(rel) in skip
                or src.name.startswith("test_v2_")
                or src.name.startswith(".env")
            ):
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    # Read archived content as data, without changing the current index or tree.
    for entry in entries:
        rel = Path(entry["file"])
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError("invalid baseline path")
        if entry["before"] is None:
            continue
        content = subprocess.check_output(
            ["git", "cat-file", "blob", f"{commit}:{rel.as_posix()}"], cwd=ROOT
        )
        if sha256(content).hexdigest() != entry["before"]:
            raise ValueError(f"baseline mismatch: {rel}")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    for key in ["data", "frontend/node_modules"]:
        (dest / key).symlink_to(ROOT / key, target_is_directory=True)
    # Read-only reference to the CURRENT journal, never a second spending ledger.
    ledger = Path("docs/finoracle-study/requests.jsonl")
    copy = dest / ledger
    shutil.copyfile(ROOT / ledger, copy)
    copy.chmod(0o444)
    print(f"Restored offline comparison only: {dest}")


if __name__ == "__main__":
    restore(Path(sys.argv[1]).resolve())
