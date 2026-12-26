"""Build standalone Windows CLI and GUI executables with PyInstaller."""

from __future__ import annotations

from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
ENTRY = SRC / "projector_tuner" / "__main__.py"
BUILD = ROOT / "build"
DIST = ROOT / "dist"


def _build_one(name: str, *, windowed: bool) -> None:
    mode_flag = "--windowed" if windowed else "--console"
    args = [
        "--onefile",
        "--noconfirm",
        "--clean",
        "--name",
        name,
        mode_flag,
        "--paths",
        str(SRC),
        "--collect-submodules",
        "pystray",
        "--specpath",
        str(BUILD),
        "--workpath",
        str(BUILD),
        "--distpath",
        str(DIST),
        str(ENTRY),
    ]
    PyInstaller.__main__.run(args)


def main() -> int:
    _build_one("projector-tuner", windowed=False)
    _build_one("projector-tuner-gui", windowed=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
