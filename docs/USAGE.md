# Using Claude Code on Parity

Human-facing guide. Not loaded into Claude's context unless you ask, so it costs nothing per session.

## Setup (once)
1. Plugins (run in Claude Code):
   - Superpowers: already installed.
   - Everything Claude Code: `/plugin marketplace add https://github.com/affaan-m/ECC` then `/plugin install ecc@ecc`.
   - Install ECC by one method only. Mixing plugin and manual installs duplicates skills and hooks.
2. ECC rules are manual: clone the ECC repo, copy `rules/common` and a Python rule pack into `~/.claude/rules/ecc/`.
3. ECC MCP servers are manual: copy only the ones you need from its `mcp-configs/mcp-servers.json` into this repo's `.mcp.json`.
4. Do not copy ECC hooks into `settings.json`; the plugin applies them.

## Session routine
1. `cd` into the repo, start `claude`.
2. One task per session. Name the file or venue: "implement Smarkets adapter, read-only".
3. For anything non-trivial: brainstorm/plan first (superpowers brainstorming, or `/ecc:plan`), approve, then build.
4. Let TDD drive arb maths changes (CLAUDE.md requires a test per change).
5. Before finishing, ask for verification output (ruff, mypy, pytest), not a claim.
6. `/clear` between unrelated tasks; `/compact` when a long task gets heavy.

## Watching token use
- `/cost` or `/usage` at the end of a session. Note the number for the first 5 sessions to get a baseline.
- Biggest levers, in order: one task per session, `/clear` often, Sonnet for routine edits and Opus only for planning, a short CLAUDE.md.
- If ECC feels heavy, disable the skills/agents you never use rather than uninstalling.
- Routing gateways (OmniRoute etc.): not needed until the baseline shows you hitting limits. If you try one, keep it on localhost and pin it to Anthropic only, so code isn't sent to unvetted providers.

## Guardrails
- Detection only. No order placement without explicit sign-off (see CLAUDE.md).
- Secrets only in `.env`. Never paste keys or venue credentials into chat.
- Odds are decimal; money is `Decimal`; commission applied before declaring an arb.

## Prompts that work
- "Plan the Matchbook adapter against `VenueAdapter`; don't write code yet."
- "Write a failing test for back-lay with 2% commission, then make it pass."
- "Run lint, types and tests and show me the output."
