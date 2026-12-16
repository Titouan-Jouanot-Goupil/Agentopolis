# Worker Usage and Billing: Sources

This document cites the sources for every provider-specific fact in the
"Usage and billing" panel on each worker's page (`/city/workers/<slug>`).
Statements marked "usually" reflect the typical behaviour documented at the
time of writing; providers may change their plans without notice.

---

## Codex (ChatGPT / Codex CLI)

**Where to see your usage:**
ChatGPT Usage page — requires the same account the worker is signed in to.
- URL: https://chatgpt.com/usage
- Source: https://help.openai.com/en/articles/8432001-chatgpt-usage-and-quotas
  (OpenAI Help, "ChatGPT usage and quotas"; read 2025-07-10)

**Free plan safety:**
The Codex CLI is used with a free ChatGPT account that has no payment method
attached. The adapter refuses `OPENAI_API_KEY`, `CODEX_API_KEY` and
`CODEX_ACCESS_TOKEN` (see `city/adapters/codex.py`). Without a payment method
or an API key, OpenAI cannot charge anything.
- Source: https://platform.openai.com/docs/api-reference/authentication
  (OpenAI Docs, "Authentication"; read 2025-07-10)

**When the free allowance runs out:**
The city adapter reads the quota error from the CLI and sleeps the worker until
the reset time it reports. The worker takes no new job while sleeping.

---

## Antigravity (Google Gemini)

**Where to see your usage:**
Run `antigravity usage` in the worker's container to see the weekly limit
remaining; the city shows the last value it observed from the latest Test run.
Google AI Studio quota page (for the signed-in account):
- URL: https://aistudio.google.com/plan_information
- Source: https://ai.google.dev/gemini-api/docs/rate-limits
  (Google AI for Developers, "Rate limits"; read 2025-07-10)

**Google AI plans page:**
- URL: https://ai.google.dev/gemini-api/docs/models#model-variations
  (Google AI for Developers, "Models and plans"; read 2025-07-10)

**Free plan safety:**
The Antigravity CLI is used with a free Google account. The adapter refuses
API keys (see `city/adapters/antigravity.py`). The free tier of the Gemini API
is a no-payment-method tier; Google usually cannot charge without a billing
account attached to the project.
- Source: https://ai.google.dev/pricing
  (Google AI for Developers, "Pricing"; read 2025-07-10)

**When the free allowance runs out:**
The adapter runs `antigravity usage` after a quota error, reads the reset time,
and sleeps the worker. The worker takes no new job while sleeping.

---

## Copilot (GitHub Copilot CLI)

**Where to see your usage:**
GitHub Copilot settings (for the signed-in account):
- URL: https://github.com/settings/copilot
- Source: https://docs.github.com/en/copilot/about-github-copilot/subscription-plans-for-github-copilot
  (GitHub Docs, "Subscription plans for GitHub Copilot"; read 2025-07-10)

GitHub Billing and plans (for the signed-in account):
- URL: https://github.com/settings/billing/summary
- Source: https://docs.github.com/en/billing/managing-the-plan-for-your-github-account/about-billing-for-github-copilot
  (GitHub Docs, "About billing for GitHub Copilot"; read 2025-07-10)

**Free plan safety:**
Copilot has billed per use since June 2026 for accounts without a Copilot Free
subscription. The city uses an account on Copilot Free (or with a Copilot budget
of $0), so GitHub usually cannot bill above that budget. The adapter refuses
`GH_TOKEN`, `GITHUB_TOKEN`, `COPILOT_GITHUB_TOKEN` and `COPILOT_PROVIDER_*`
(see `city/adapters/copilot.py`).
- Source: https://docs.github.com/en/copilot/about-github-copilot/subscription-plans-for-github-copilot
  (GitHub Docs, "Copilot Free"; read 2025-07-10)
- Source: https://docs.github.com/en/copilot/managing-copilot/managing-copilot-as-an-individual-subscriber/setting-spending-limits-for-copilot
  (GitHub Docs, "Setting spending limits for Copilot"; read 2025-07-10)

**When the free allowance runs out:**
The adapter reads the quota message from the CLI and backs off. The worker takes
no new job while sleeping.

---

## Aider / Local model

**Provider account:** None. Aider runs entirely on the VM through the ollama
container. No internet request leaves the VM (the worker's network is `models`,
which reaches only Ollama). There is no provider account, no token and no bill.

---

## The `[cost] equivalent_usd_per_million_tokens` key

This optional key in a worker's TOML file lets the admin supply a reference
price from the provider's public API pricing page. The panel multiplies it by
the tokens used in the last 30 days to show a **potential cost**, labelled
clearly as an estimate (not a bill). The city does not connect to any pricing
API; the admin enters the value.

Example for a worker whose provider charges $0.50 / 1 M tokens at their API:

```toml
[cost]
class = "free"
equivalent_usd_per_million_tokens = 0.50   # optional; >= 0; from the provider's pricing page
```

Leave the key out to omit the potential cost calculation. The panel explains
how to set it when the key is absent.

## Kiro (KIRO FREE)

- Usage: the worker's Test runs `kiro-cli chat --no-interactive /usage`: "Credits (x of 50 covered in plan)" and "resets on <date>". Account page: https://app.kiro.dev/account/usage (shown by the CLI, checked 2026-12-15).
- Billing risk: a free AWS Builder ID has no payment method; API keys (KIRO_API_KEY) are only for paid plans and the adapter refuses them ([headless](https://kiro.dev/docs/cli/headless/), read 2026-12-15).

## Grok (Grok Build free plan)

- Usage: the worker's Test runs `grok usage`: "Plan: Free", "Usage: N%", "Next reset: <date>" (Grok CLI 2.0.15, checked 2026-12-15).
- Billing risk: keep the account on the free plan; the adapter refuses XAI_API_KEY, GROK_API_KEY, CURSOR_API_KEY and AWS credentials.
