# Skills

All skills live here and deploy to `~/.ai/skills/`. Neither Claude nor Codex reads this folder, so a skill is **off** until linked.

To turn one on, add a one-line link file containing `../../.ai/skills/<name>`:

- Claude: `private_dot_claude/skills/symlink_<name>`
- Codex: `private_dot_codex/skills/symlink_<name>`

Delete the link file to turn it off again. Currently linked (both agents): `with-the-power-of-friendship`, `netlify-publish`, `imagegen`, `weekly-report`, `webread`, `youtube-research`, `share-chat`, `price-hunt`, `support-chat`, `humanizer`, `design-taste-frontend`.

| Skill | Origin | Notes |
|---|---|---|
| arxiv2md | old setup, Mac Codex | SKILL.md only; the arxiv2md source project itself isn't vendored |
| commit-planner | old setup | |
| long-running-experiment-ops | old setup, Mac Codex | |
| peer-review-idea-loop | old setup, Mac Codex | |
| cluster-compute | swarm5 Codex | |
| draft-goal-condition | old setup, Mac Codex | Codex-specific (`/goal`) |
| cursor-canvas | old setup, Mac Codex | Codex + Cursor Canvas specific |
| with-the-power-of-friendship | swarm5 Claude Code, 2026-11-06 | Uses `~/bin/panel-ask` (needs both `claude` and `codex` CLIs) |
| netlify-publish | Mac Claude Code, 2026-11-08 | Uses `npx netlify-cli`; login token stays in the CLI's own config, not here |
| imagegen | swarm5 Claude Code, 2026-11-12 | Uses `~/bin/imagegen` (OpenAI + Gemini image APIs); keys in the `imagegen` secret purpose, `~/.config/secrets/imagegen.env`, stored age-encrypted (`dot_config/private_secrets/encrypted_private_imagegen.env.age`) |
| weekly-report | swarm5 Claude Code, 2026-11-16 | One-page LaTeX advisor report; reports live in `~/code/weekly-reports`; needs `latexmk`, `pdfinfo`, `chat2md` |
| webread | Mac Claude Code, 2026-11-16 | Uses `~/bin/webread` (curl_cffi → headless Camoufox → Wayback); browser step needs no sudo but downloads Camoufox on first use |
| youtube-research | Mac Claude Code, 2026-11-22 | Uses `~/bin/ytread` (yt-dlp for search, info, comments and frames; youtube-transcript-api; local FluidAudio transcription on the Mac via `ytread setup-local`; paid Gemini only with `--paid`, key via `with-secret`) |
| share-chat | Mac Claude Code, 2026-11-22 | Uses `~/bin/share-chat` (renders a session as a ChatGPT-style page; `--publish` deploys to one Netlify site via `npx netlify-cli`); site ID and links in `~/.config/share-chat/config.json`, local site copy in `~/.local/share/share-chat/site` |
| price-hunt | Mac Claude Code, 2026-12-02 | Uses `~/bin/pricehunt` (wrapper for `scripts/pricehunt.py` in the skill; H-E-B, Walmart, Target, Amazon adapters in `scripts/stores/`); private prefs (home store ids, ZIP, cards) in `~/.config/price-hunt/prefs.json`, template `prefs.example.json`; caches in `~/.cache/price-hunt/`. Mac only for now |
| support-chat | Mac Claude Code, 2026-12-04 | Guidelines only, no script; lessons from a support chat driven in the user's Chrome |
| humanizer | [blader/humanizer](https://github.com/blader/humanizer) v4.0.0, commit `a32f244`, MIT | Upstream files unchanged except one added line per agent making it manual-only (see below) |
| design-taste-frontend | [Leonxlnx/taste-skill](https://github.com/Leonxlnx/taste-skill) 2.5.1, commit `952435f`, MIT | Only `SKILL.md` (plus the manual-only lines) and `agents/openai.yaml` are in this repo. `assets/`, `library/`, `references/` and `scripts/` are links into `~/.ai/vendor/taste-skill/`, which chezmoi downloads from the pinned commit (`.chezmoiexternal.toml`, about 39 MB of scripts and photos). Its scripts need Node 22+ and Chrome; its `Stop` hook (Claude only) runs the skill's own `scripts/gate.mjs` finish check while the skill is active |

## Third-party skills

Copied from upstream at a fixed commit, with no automatic updates. Both are **manual-only**: the agent never picks them up by itself, only when the user calls them (Claude: `/humanizer`, `/design-taste-frontend`; Codex: `$humanizer`, `$design-taste-frontend`). That is one added line in each agent's file:

- `SKILL.md` frontmatter: `disable-model-invocation: true` (Claude)
- `agents/openai.yaml`: `policy: allow_implicit_invocation: false` (Codex)

To update one: fetch the new upstream `SKILL.md`, add the `disable-model-invocation` line back, and for taste-skill bump the commit in `.chezmoiexternal.toml`; then update the commit in the table above.
