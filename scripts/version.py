"""Reelsift's version lives in four places; this keeps them the same.

    python scripts/version.py bump 1.4.1     set it everywhere (and start the release notes), for a pull request
    python scripts/version.py check [v1.4.1] all the same (and the same as the tag, if given), with release notes

The places: pyproject.toml, reelsift/__init__.py, and the phone app's versionName in android/app/build.gradle.kts
(its versionCode goes up by one with each new version). The release notes are docs/releases/v<version>.md.
Pull requests run `check`, so a release can't fail after its tag for a version left behind. Nothing here
commits, tags or pushes.
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACES = {   # file: (pattern with the version as group 2, how it's written)
    "pyproject.toml": (r'(?m)^(version = ")([^"]+)(")', 'version = "{v}"'),
    "reelsift/__init__.py": (r'(__version__ = ")([^"]+)(")', '__version__ = "{v}"'),
    "android/app/build.gradle.kts": (r'(versionName = ")([^"]+)(")', 'versionName = "{v}"'),
}
GRADLE = "android/app/build.gradle.kts"
VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def _read(root: str, rel: str) -> str:
    with open(os.path.join(root, rel), encoding="utf-8") as f:
        return f.read()


def _write(root: str, rel: str, text: str) -> None:
    with open(os.path.join(root, rel), "w", encoding="utf-8", newline="") as f:
        f.write(text)


def notes_file(v: str) -> str:
    return f"docs/releases/v{v}.md"


def versions(root: str = ROOT) -> dict:
    """{file: version written there}"""
    out = {}
    for rel, (pat, _) in PLACES.items():
        m = re.search(pat, _read(root, rel))
        out[rel] = m.group(2) if m else None
    return out


def check(tag: str | None = None, root: str = ROOT) -> list[str]:
    """What's wrong (empty when all is well)."""
    vs = versions(root)
    problems = [f"{rel}: no version found" for rel, v in vs.items() if v is None]
    found = sorted({v for v in vs.values() if v})
    if len(found) > 1:
        problems.append("the version isn't the same everywhere: "
                        + ", ".join(f"{rel} {v}" for rel, v in vs.items())
                        + " (python scripts/version.py bump X.Y.Z sets them all)")
    if tag and found and f"v{found[0]}" != tag:
        problems.append(f"the tag {tag} isn't the version in the files ({found[0]})")
    if found and len(found) == 1:
        p = os.path.join(root, notes_file(found[0]))
        if not os.path.isfile(p) or not open(p, encoding="utf-8").read().strip():
            problems.append(f"{notes_file(found[0])} is missing or empty: the release description goes there")
    return problems


def bump(v: str, root: str = ROOT) -> list[str]:
    """Set version `v` everywhere. Returns the files changed. Running it again changes nothing."""
    if not VERSION.match(v):
        raise SystemExit(f"{v!r} isn't a version like 1.4.1")
    changed = []
    gradle_before = versions(root)[GRADLE]
    for rel, (pat, fmt) in PLACES.items():
        text = _read(root, rel)
        new = re.sub(pat, fmt.format(v=v), text, count=1)
        if rel == GRADLE and gradle_before != v:              # a new version for the app: one more versionCode
            new = re.sub(r"versionCode = (\d+)", lambda m: f"versionCode = {int(m.group(1)) + 1}", new, count=1)
        if new != text:
            _write(root, rel, new)
            changed.append(rel)
    notes = os.path.join(root, notes_file(v))
    if not os.path.exists(notes):
        os.makedirs(os.path.dirname(notes), exist_ok=True)
        _write(root, notes_file(v), f"# Reelsift {v}\n\nWhat's new, in a sentence.\n\n### New\n\n- \n")
        changed.append(notes_file(v))
    return changed


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "bump":
        changed = bump(argv[1])
        print("Changed: " + (", ".join(changed) if changed else "nothing (already that version)"))
        if notes_file(argv[1]) in changed:
            print(f"Write the release description in {notes_file(argv[1])} before the pull request.")
        return 0
    if argv and argv[0] == "check":
        problems = check(argv[1] if len(argv) > 1 else None)
        for p in problems:
            print("::error::" + p if os.environ.get("GITHUB_ACTIONS") else p)
        if not problems:
            print(f"Version {next(iter(versions().values()))} everywhere, with release notes.")
        return 1 if problems else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
