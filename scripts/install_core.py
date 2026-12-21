"""Install the native core named in tests/core.lock, refusing a wheel whose hash differs.

    uv run python scripts/install_core.py

It picks the wheel for this machine, downloads it from that repository's GitHub Release, checks
its SHA-256 against the lock file, and only then installs it into the project environment
(docs/adr/0017). Standard library only.
"""

import hashlib
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

LOCK = Path(__file__).resolve().parent.parent / "tests" / "core.lock"


def read_lock(text: str) -> tuple[str, str, dict[str, str]]:
    """The repo, the tag, and the hash of each wheel by file name."""
    repo = tag = ""
    hashes: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("repo ="):
            repo = line.split("=", 1)[1].strip()
        elif line.startswith("tag ="):
            tag = line.split("=", 1)[1].strip()
        else:
            digest, name = line.split()
            hashes[name] = digest
    if not (repo and tag and hashes):
        raise SystemExit("core.lock needs repo, tag and at least one wheel")
    return repo, tag, hashes


def pick(hashes: dict[str, str], system: str, machine: str) -> str:
    """The wheel file for this system and CPU."""
    if system == "Linux" and machine in ("x86_64", "AMD64"):
        wanted = "manylinux"
    elif system == "Darwin" and machine == "x86_64":
        wanted = "macosx_10_12_x86_64"
    elif system == "Darwin" and machine == "arm64":
        wanted = "macosx_11_0_arm64"
    else:
        raise SystemExit(f"no native core wheel for {system} {machine}")
    for name in hashes:
        if wanted in name:
            return name
    raise SystemExit(f"core.lock has no wheel for {system} {machine}")


def main() -> None:
    repo, tag, hashes = read_lock(LOCK.read_text())
    name = pick(hashes, platform.system(), platform.machine())
    url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / name
        with urllib.request.urlopen(url, timeout=60) as response:
            wheel.write_bytes(response.read())
        got = hashlib.sha256(wheel.read_bytes()).hexdigest()
        if got != hashes[name]:
            raise SystemExit(
                f"{name}: SHA-256 is {got}, core.lock says {hashes[name]}. Not installed."
            )
        print(f"{name}: hash ok")
        subprocess.run(
            ["uv", "pip", "install", "--python", sys.executable, "--force-reinstall", str(wheel)],
            check=True,
        )


if __name__ == "__main__":
    main()
