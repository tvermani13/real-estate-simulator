"""Fetch only the pinned vendor executable after verifying its release archive."""

import hashlib
import io
import os
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

VERSION = "v0.0.23"
ARCHIVES = {
    "darwin-arm64": "945de1baef2786169f61ea487e6ba5d97ceaa675fa4d4be6f96908eba70232e7",
    "linux-arm64": "eb2613d8d6dbcfdb6ed1babf9e7cedb031a4294e9ebddeead74b59621a06787a",
    "linux-amd64": "efec9415c4a565f569d93cb535782428bf53d0ec9566afbb80a352e8525c192f",
    "darwin-amd64": "26de56db159b428c583e29ddeaf5fdce29847c42bf9cd3b2e05c33ff9fdf11ee",
}


def install(target: Path) -> None:
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(platform.machine(), platform.machine())
    system = f"{platform.system().lower()}-{arch}"
    digest = ARCHIVES[system]
    name = f"tunnel-client-{VERSION}-{system}.zip"
    url = f"https://github.com/openai/tunnel-client/releases/download/{VERSION}/{name}"
    with urllib.request.urlopen(url, timeout=60) as response:
        archive = response.read(100 * 1024 * 1024)
    if hashlib.sha256(archive).hexdigest() != digest:
        raise RuntimeError("Tunnel client release digest mismatch")
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        binary = package.read("tunnel-client")
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_suffix(".partial")
    pending.write_bytes(binary)
    pending.chmod(0o755)
    os.replace(pending, target)
    print(f"Verified {name}")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
