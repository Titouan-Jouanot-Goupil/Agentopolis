"""Download a pinned Codex release asset and check its SHA-256 (build stage only).

Usage: python fetch_codex.py <version> <arch: amd64|arm64> <sha256> <dest> [name]

name is the asset's program: codex (default) or codex-code-mode-host, which
Codex runs for its command tool and expects next to itself.
"""

import hashlib
import io
import sys
import tarfile
import urllib.request

TARGETS = {"amd64": "x86_64-unknown-linux-musl", "arm64": "aarch64-unknown-linux-musl"}
NAMES = ("codex", "codex-code-mode-host")


def main(version: str, arch: str, sha256: str, dest: str, name: str = "codex") -> None:
    if name not in NAMES:
        sys.exit(f"unknown asset {name!r}: one of {', '.join(NAMES)}")
    target = TARGETS[arch]
    url = f"https://github.com/openai/codex/releases/download/rust-v{version}/{name}-{target}.tar.gz"
    with urllib.request.urlopen(url, timeout=300) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: got {digest}, expected {sha256}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = tar.getmember(f"{name}-{target}")
        src = tar.extractfile(member)
        if src is None:
            sys.exit(f"the archive has no {name} binary")
        with open(dest, "wb") as out:
            out.write(src.read())
    print(f"{name} {version} ({arch}) verified: {digest}")


if __name__ == "__main__":
    main(*sys.argv[1:6])
