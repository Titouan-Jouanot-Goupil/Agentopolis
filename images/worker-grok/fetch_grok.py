"""Download a pinned Grok CLI (Grok Build, xAI) release and check its SHA-256 (build stage only).

Usage: python fetch_grok.py <version> <arch: amd64|arm64> <sha256> <dest>

xAI publishes <object>.sha256 next to every build at https://x.ai/cli/unified/ (the
check its install script makes); the expected value is pinned in the Dockerfile.
"""

import hashlib
import sys
import urllib.request

PLATFORMS = {"amd64": "linux-x86_64", "arm64": "linux-aarch64"}
HEADERS = {"User-Agent": "agentopolis-image-build"}


def main(version: str, arch: str, sha256: str, dest: str) -> None:
    url = f"https://x.ai/cli/unified/agent-host-{version}-{PLATFORMS[arch]}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=900) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: got {digest}, expected {sha256}")
    with open(dest, "wb") as out:
        out.write(data)
    print(f"grok {version} ({arch}) verified: {digest}")


if __name__ == "__main__":
    main(*sys.argv[1:5])
