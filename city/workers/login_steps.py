"""How to sign each kind of worker in again: the procedures that worked, shown on the
worker's page ("How to log in again") and tested to cover every adapter that needs a login.

Keep them short, exact and in the order the admin follows them. docs/WORKERS.md's
"Log in (...)" bullets describe the same flows in more detail.
"""

from __future__ import annotations

LOGIN_STEPS: dict[str, list[str]] = {
    "codex": [
        "Press Log in on this page.",
        "Open the auth.openai.com link it shows, on any device, and sign in with the free ChatGPT account for the city.",
        "Enter the one-time code shown here. Device code sign-in must be allowed in that account's security settings.",
        "Wait for \"Log in: done\", then press Test.",
    ],
    "antigravity": [
        "Press Log in on this page.",
        "Open the Google sign-in link it shows and sign in with the Google account for the city.",
        "Copy the authorization code Google shows (or the whole address it sends you to), paste it in the box, press Send the code.",
        "Wait for \"Log in: done\", then press Test. The VM's CPU type must be host (PCLMUL and AVX2).",
    ],
    "copilot": [
        "Press Log in on this page.",
        "Open https://github.com/login/device and enter the code shown here; approve with the GitHub account for the city.",
        "Wait for \"Log in: done\", then press Test.",
        "Keep the account on Copilot Free with no payment method, or a Copilot budget of $0.",
    ],
    "kiro": [
        "Press Log in on this page.",
        "Open the view.awsapps.com link it shows and check the code matches.",
        "Sign in with the free AWS Builder ID for the city and approve.",
        "Wait for \"Log in: done\", then press Test.",
    ],
    "claude": [
        "Press Log in on this page.",
        "Open the claude.ai link it shows and sign in with your own Claude account (your subscription, never an API key).",
        "Copy the code Claude shows, paste it in the box, press Send the code; the long-lived token is saved in this"
        " worker's own volume and never shown.",
        "On claude.ai, Settings, Usage: keep extra usage off, or work past the limit is billed.",
        "Wait for \"Log in: done\", then press Test. The worker only takes jobs on audit days (only_during = \"audit\").",
    ],
    "grok": [
        "Press Log in on this page and open the cursor.com link in a browser signed in to the Grok account; approve.",
        "If that page only shows the install command (it did on 2026-12-14), use the fallback: on your own computer run"
        " curl -fsSL https://x.ai/cli/unified/install.sh | bash, start grok and sign in.",
        "Give the planner the content of ~/.grok/auth.json from that computer; it copies it into this worker's volume"
        " (city_login-<file name>, owner 10001, mode 600). The login is then shared with your computer.",
        "Press Test.",
    ],
}


def steps_for(adapter: str | None) -> list[str]:
    return LOGIN_STEPS.get(adapter or "", [])


def looks_signed_out(*texts: str | None) -> bool:
    """A test or job error that says the worker is not signed in (any adapter's wording)."""
    words = ("not signed in", "not logged in", "log in on the workers page", "press log in")
    return any(w in (t or "").lower() for t in texts for w in words)
