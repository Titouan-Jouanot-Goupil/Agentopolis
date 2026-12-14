"""Download a pinned Kiro CLI release and check its SHA-256 (build stage only).

Usage: python fetch_kiro.py <version> <arch: amd64|arm64> <sha256> <dest-dir>

The SHA-256 is the one Kiro publishes for the archive in
https://prod.download.cli.kiro.dev/stable/index.json (the same check its install script makes).
"""

import hashlib
import io
import sys
import tarfile
import urllib.request

ASSETS = {"amd64": "kirocli-x86_64-linux.tar.gz", "arm64": "kirocli-aarch64-linux.tar.gz"}


def main(version: str, arch: str, sha256: str, dest: str) -> None:
    url = f"https://prod.download.cli.kiro.dev/stable/{version}/{ASSETS[arch]}"
    with urllib.request.urlopen(url, timeout=600) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: got {digest}, expected {sha256}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = tar.getmember("kirocli/bin/kiro-cli")
        src = tar.extractfile(member)
        if src is None:
            sys.exit("the archive has no kiro-cli binary")
        with open(f"{dest}/kiro-cli", "wb") as out:
            out.write(src.read())
    print(f"kiro-cli {version} ({arch}) verified: {digest}")


if __name__ == "__main__":
    main(*sys.argv[1:5])
