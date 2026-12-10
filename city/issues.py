"""Fetch the repository owner's open GitHub issues. Standard library only.

    python -m city.issues <owner>/<repo>
        one line "CITY-RESULT {"issues": [...]}" or "CITY-ERROR <why>"

The dispatcher runs it in a short-lived container from the city-app image on the
egress network, because the dispatcher itself has no internet. It sends no token:
the repository is public, and GitHub allows 60 such requests an hour per address.

Only the owner's issues come back. The repository is public, so anyone can open an
issue, and an unattended planner run reads them: an issue from anyone else (or a
pull request) is dropped here, before it reaches the database or a prompt.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
MAX_PAGES = 3                    # 300 open issues of the owner are plenty
MAX_TITLE = 300
MAX_BODY = 8000


def valid_repo(repo: str) -> bool:
    return bool(REPO_RE.match(repo or "")) and ".." not in repo


def get(url: str, timeout: float = 20) -> list:
    req = urllib.request.Request(url, headers={"User-Agent": "agentopolis-city",
                                               "Accept": "application/vnd.github+json",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 - fixed https host
        data = json.load(r)
    if not isinstance(data, list):
        raise ValueError("GitHub did not answer with a list")
    return data


def owners_issues(items: list, owner: str) -> list[dict]:
    """The owner's issues among GitHub's answer: no pull requests, nobody else's."""
    out = []
    for i in items:
        if not isinstance(i, dict) or "pull_request" in i:
            continue
        login = str((i.get("user") or {}).get("login") or "")
        if login.lower() != owner.lower() or i.get("author_association") != "OWNER":
            continue
        try:
            number = int(i["number"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"number": number, "title": str(i.get("title") or "")[:MAX_TITLE],
                    "body": str(i.get("body") or "")[:MAX_BODY], "author": login,
                    "url": str(i.get("html_url") or ""), "updated_at": str(i.get("updated_at") or "")})
    return out


def fetch(repo: str, fetcher=None) -> list[dict]:
    fetcher = fetcher or get            # looked up at call time, so tests can replace it
    owner = repo.split("/", 1)[0]
    issues: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        items = fetcher(f"{API}/repos/{repo}/issues?state=open&creator={owner}&per_page=100&page={page}")
        issues += owners_issues(items, owner)
        if len(items) < 100:
            break
    return sorted(issues, key=lambda i: i["number"])


def main(argv: list[str]) -> int:
    repo = argv[0] if argv else ""
    if not valid_repo(repo):
        print(f"CITY-ERROR not a GitHub repository name (owner/repo): {repo[:100]!r}", flush=True)
        return 1
    try:
        issues = fetch(repo)
    except urllib.error.HTTPError as exc:
        print(f"CITY-ERROR GitHub answered {exc.code} for {repo}", flush=True)
        return 1
    except (OSError, ValueError) as exc:
        print(f"CITY-ERROR cannot read the issues of {repo}: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
        return 1
    print("CITY-RESULT " + json.dumps({"issues": issues}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
