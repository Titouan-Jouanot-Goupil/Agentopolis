"""Download a pinned Antigravity CLI release asset and check its SHA-256 (build stage only).

Usage: python fetch_antigravity.py <version> <arch: amd64|arm64> <sha256> <dest>

The SHA-256 is the digest GitHub publishes for the release asset
(https://api.github.com/repos/google-antigravity/antigravity-cli/releases).
"""

import hashlib
import io
import sys
import tarfile
import urllib.request

ASSETS = {"amd64": "agy_cli_linux_x64.tar.gz", "arm64": "agy_cli_linux_arm64.tar.gz"}


def main(version: str, arch: str, sha256: str, dest: str) -> None:
    url = f"https://github.com/google-antigravity/antigravity-cli/releases/download/{version}/{ASSETS[arch]}"
    with urllib.request.urlopen(url, timeout=600) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: got {digest}, expected {sha256}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        src = tar.extractfile(tar.getmember("antigravity"))
        if src is None:
            sys.exit("the archive has no antigravity binary")
        with open(dest, "wb") as out:
            out.write(src.read())
    print(f"antigravity {version} ({arch}) verified: {digest}")


if __name__ == "__main__":
    main(*sys.argv[1:5])
