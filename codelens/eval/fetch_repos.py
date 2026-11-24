"""Fetch the pinned open-source repositories used by the frozen evaluation.

No network is needed when the repositories are already present (for example in
an offline grading environment); the script only verifies their commit hashes.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
from pathlib import Path

import yaml

from codelens.models import RepoSpec


def protocol_path() -> Path:
    return Path(__file__).with_name("protocol.yaml")


def load_specs() -> list[RepoSpec]:
    data = yaml.safe_load(protocol_path().read_text(encoding="utf-8"))
    return [
        RepoSpec(
            name=r["name"],
            url=r["url"],
            ref=str(r["ref"]),
            commit=r["commit"],
            primary=bool(r.get("primary", False)),
        )
        for r in data["repositories"]
    ]


def protocol_hash() -> str:
    """Hash protocol + questions: publish this with every result table."""
    h = hashlib.sha256()
    for path in (protocol_path(), Path(__file__).with_name("questions.json")):
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


GIT_TIMEOUT = 180


def git(repo: Path, *args: str, check: bool = True) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        if check:
            raise RuntimeError(f"git {' '.join(args)} timed out in {repo}") from exc
        return ""
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def fetch_one(spec: RepoSpec, data_dir: Path) -> Path:
    target = data_dir / "repos" / spec.name
    if not (target / ".git").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [
                    "git", "clone", "--quiet", "--depth", "1",
                    "--branch", spec.ref, spec.url, str(target),
                ],
                check=True,
                timeout=GIT_TIMEOUT,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise RuntimeError(f"git clone timed out for {spec.name}") from exc
    current = git(target, "rev-parse", "HEAD")
    if current != spec.commit:
        # A shallow clone may not contain the exact commit; fall back to fetch.
        git(target, "fetch", "--quiet", "--depth", "1", "origin", spec.commit, check=False)
        git(target, "checkout", "--quiet", spec.commit)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    print(f"protocol_hash={protocol_hash()}")
    for spec in load_specs():
        path = fetch_one(spec, args.data_dir)
        commit = git(path, "rev-parse", "HEAD")
        print(f"{spec.name}: {commit} at {path}")


if __name__ == "__main__":
    main()
