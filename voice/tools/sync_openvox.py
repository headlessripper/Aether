"""Keeps Aether's copy of OpenVox (voice/openvox) and the OpenVox checkout in step.

    python sync_openvox.py status [--upstream PATH]
    python sync_openvox.py pull FILE... [--upstream PATH]   upstream -> Aether
    python sync_openvox.py push FILE... [--upstream PATH]   Aether -> upstream (then commit it there)

FILE is relative to the package, e.g. stt/engine.py. Default upstream: ~/Documents/OpenVox-main.
Nothing is copied without naming the files.
"""
from __future__ import annotations

import filecmp
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "openvox"
OURS_ONLY = {"VENDORED.md", "CHANGES-AETHER.md", "LICENSE"}


def files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


def main(argv: list[str]) -> int:
    up = Path.home() / "Documents" / "OpenVox-main" / "openvox"
    if "--upstream" in argv:
        i = argv.index("--upstream")
        up = Path(argv[i + 1]) / "openvox" if (Path(argv[i + 1]) / "openvox").is_dir() else Path(argv[i + 1])
        del argv[i:i + 2]
    if not argv or not up.is_dir():
        print(__doc__ if argv else __doc__)
        if not up.is_dir():
            print(f"No OpenVox checkout at {up}")
        return 1
    cmd, names = argv[0], argv[1:]
    ours, theirs = files(HERE) - OURS_ONLY, files(up)
    if cmd == "status":
        changed = sorted(f for f in ours & theirs if not filecmp.cmp(HERE / f, up / f, shallow=False))
        for f in changed:
            print(f"changed   {f}")
        for f in sorted(ours - theirs):
            print(f"aether    {f}")
        for f in sorted(theirs - ours):
            print(f"upstream  {f}")
        if not changed and ours == theirs:
            print("Identical.")
        return 0
    src, dst = (up, HERE) if cmd == "pull" else (HERE, up) if cmd == "push" else (None, None)
    if src is None or not names:
        print(__doc__)
        return 1
    for n in names:
        (dst / n).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / n, dst / n)
        print(f"{cmd}ed {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
