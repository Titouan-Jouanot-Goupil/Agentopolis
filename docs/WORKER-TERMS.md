# Terms of use of the city's workers

A practical review, not legal advice. Breaking a provider's terms of service is a contract
matter: the realistic consequence is a suspended account, not legal action. Reviewed
2026-12-15; re-check when a provider changes its terms or the city changes how it uses one.

What keeps the city on the safe side, for every worker: the provider's official tool only
(no scraping, no website automation), one account per provider (never several free
accounts to get around limits), never an API key or a paid path, and a worker that
sleeps when its quota is reached.

| Worker | How the city uses it | Assessment |
|---|---|---|
| Codex (ChatGPT Free) | Official Codex CLI, `codex exec`, the owner's account | Low risk: the intended use of the CLI. |
| Antigravity (Google, free) | Official CLI, `antigravity -p` | Low risk: Google's headless guide documents scripts and CI; the terms read in 2026-12-11 (WORKER-OPTIONS.md) do not discuss unattended use. |
| Copilot (GitHub Copilot Free) | Official CLI, `copilot -p`, the owner's main GitHub account | Low to medium: programmatic mode is listed for the Free plan; keep usage light (one job at a time) because it is the owner's main account. |
| Kiro (AWS Builder ID, KIRO FREE) | Official CLI, `kiro-cli chat --no-interactive` with a stored login | Low: Kiro's headless page says headless mode "can use a stored login or an API key"; only API keys are limited to paid plans. |
| Grok (Grok Build free plan) | Official CLI, `grok -p`, with `~/.grok/auth.json` copied from the owner's computer | Medium: the device sign-in did not finish from the server, so the owner's session was copied; the consumer terms could not be read automatically (HTTP 403) and no source found addresses using one session on two machines. Prefer a fresh sign-in on the server when xAI's flow works. |
| Local model (Qwen2.5-Coder 3B) | Ollama on the VM | Low for personal, non-commercial use; check the model's license before any commercial use. |
| Planner (Claude Code on the owner's Pro plan) | Unmodified Claude Code, signed in with the owner's own subscription, interactive and headless (`claude -p`) runs | Low for the owner's own projects. Anthropic's consumer terms forbid automated access "except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it"; Claude Code's legal page explicitly covers signing in to the unmodified binary with one's own subscription and says Pro limits "assume ordinary, individual usage of Claude Code and the Agent SDK". Keep it for the owner's own work, never for other people, and never put the Claude login into tools other than Claude Code. The planned Claude (Pro) worker (job 206) must stay within that: unmodified Claude Code, the owner's own projects, within the plan's limits. |

## The owner's decision on members' questions (2026-12-23)

The Claude (Pro) worker may answer members' questions on the Chat page. The assessment above advises to
keep the plan for the owner's own work, because Claude Code's legal page assumes "ordinary, individual
usage"; the owner knows it and accepts it. What limits it: it answers only while no other allowed worker is
free, at most 3 questions wait per person, and the owner can refuse it for any member (Accounts page).

## Sources (read 2026-12-15)

- Kiro, headless mode: https://kiro.dev/docs/cli/headless/ ("Headless mode can use a stored login or an API key set as the KIRO_API_KEY environment variable"; "API key authentication is only available for Kiro Pro, Pro+, Pro Max, and Power subscribers"; page updated December 14, 2026).
- Anthropic consumer terms: https://www.anthropic.com/legal/consumer-terms (effective October 8, 2025).
- Claude Code legal and compliance: https://code.claude.com/docs/en/legal-and-compliance.
- xAI consumer terms: https://x.ai/legal/terms-of-service (not readable by the city's fetcher on 2026-12-15).
- Earlier research on Codex, Antigravity, Gemini CLI, Qwen Code, OpenCode, Lovable: docs/WORKER-OPTIONS.md.
- Copilot Free plan features: https://github.com/features/copilot/plans.
