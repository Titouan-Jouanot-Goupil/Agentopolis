"""Download a pinned file and check its SHA-256 (build stage only).

Usage: python fetch.py <url> <sha256> <dest>
Streams to disk, so a 400 MB binary never sits in memory.
"""

import hashlib
import os
import sys
import urllib.request


def main(url: str, sha256: str, dest: str) -> None:
    digest = hashlib.sha256()
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    with urllib.request.urlopen(url, timeout=600) as resp, open(dest + ".part", "wb") as out:
        while chunk := resp.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != sha256:
        os.unlink(dest + ".part")
        sys.exit(f"checksum mismatch for {url}: got {digest.hexdigest()}, expected {sha256}")
    os.replace(dest + ".part", dest)
    os.chmod(dest, 0o755)
    print(f"{url} verified: {sha256}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
