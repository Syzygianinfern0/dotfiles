# Using it

## Shortcuts

| Keys / command | Does |
| --- | --- |
| `Ctrl-R` | fuzzy-search history (fzf) |
| `Ctrl-T` | fuzzy-pick a file and insert its path |
| `Alt-C` | fuzzy-pick a subdirectory and cd into it |
| `Ctrl-Space` | accept the grey autosuggestion |
| `↑` | history menu (zsh-autocomplete) |
| `Option-Backspace` | delete one path segment or word |
| `z foo` · `zi foo` · `z -` | jump to a frequent folder matching `foo` · pick from matches · go back |

Start a command with a space to keep it out of history.

## Aliases and functions

| Command | Does |
| --- | --- |
| `ls` · `ll` · `la` · `lt` | eza: list · long · long incl. hidden · tree |
| `cat` | bat without paging |
| `df` | duf |
| `tn name` · `ta name` · `tl` | tmux new · attach · list sessions |
| `Shift-←/→` (in tmux) | move the current window left/right |
| `brewup` | brew update + upgrade + cleanup |
| `dji_merge` | concatenate the DJI `.MP4` clips in this folder |
| `dji_chapters` | print chapter timestamps for those clips |

The `ls`, `cat` and `df` aliases are skipped in Claude Code agent shells (`CLAUDECODE=1`): Claude Code replays your interactive aliases for every agent command, and eza, bat and duf reject standard flags such as `ls -lt`, `cat -v` and `df -h`. Codex runs non-interactive shells, which never load these aliases.

## Scripts in `~/bin`

`~/bin` (first on PATH) holds personal scripts, tracked in the repo under `bin/`:

| Command | Does |
| --- | --- |
| `chat2md [session-id] [-o out.md]` | print a Claude Code or Codex session as Markdown: human messages and final replies only (default: latest session of either agent in this folder; reads Codex's `.jsonl.zst` with Python 3.14+ or the `zstd` command) |
| `check-swarm5-ssh [host] [interval]` | poll until `host` (default `swarm5`) accepts ssh, then notify |
| `gpu_run [options] -- <command>` | wait for free GPU(s), hold them, and run the command on them (`--status` for per-GPU usage, `--help` for options). For a job that must have the card to itself, including one running in Docker: `gpu_run --docker --reserve-mib 200000 --headroom-mib 16384 -- <command>` keeps the free memory at the headroom for the whole run and gives memory back only to the job. Sharing rule, for other users whatever scheduler they run: your jobs may hold all but a quarter of the cards (6 of 8); past that only cards that have been empty for 30 min (`--leave-free`, `--borrow-after`, `--max-gpus`/`GPU_RUN_MAX_GPUS`, `--greedy` to ignore it). Empty times come from a once-a-minute `gpu_run --sample` that a chezmoi script adds to the crontab on Linux hosts with NVIDIA GPUs. Deployed mode 0700 so other users on shared servers can't read or run it |
| `rc-projects [--list] [--prune]` | keep a Claude Code Remote Control server (bypass-permissions mode) running in each project you're actively working in, so you can start a session there from the Claude app or claude.ai/code: the projects where you started at least 3 Claude Code or Codex sessions in the last 14 days (top 5), plus the paths in `~/.config/rc-projects/pinned`. One window per project in the tmux session `rc`; `--list` shows the ranking. A server stops on its own once its project has had no session for 30 days (pinned ones never stop); `--prune` also stops ones that just dropped out of the top 5. Runs at reboot and hourly from the crontab only on machines with `rc_projects = true` in `~/.config/chezmoi/chezmoi.toml` (Linux) |
| `llmctl status\|stop\|logs\|tunnel\|ui` | Mac only: manage the on-demand local models served from swarm5 through llama-swap (OpenCode starts them on the first request; this shows, stops or tails them and restarts the SSH tunnel) |
| `with-secret <purpose> -- <command>` | run a command with one purpose's API keys from `~/.config/secrets/` (`--list` to see purposes, `--add <purpose>` to add a key; see [secrets](secrets.md)) |

## Machine-local overrides

Not tracked; sourced if present:

- `~/.config/zsh/env.local`: read by `.zshenv`, so every shell (scripts too). Good for env vars and PATH.
- `~/.config/zsh/local.zsh`: read last by `.zshrc`. Good for per-host aliases, secrets and tweaks.
- `~/.config/bash/local.bash` (Linux): read last by an interactive `.bashrc`.

## Bash on the servers

The servers' login shell is bash. The managed `~/.bash_profile` hands a plain `ssh host` session to zsh, but stays in bash for `bash -lc cmd`, `ssh host cmd`, agent backends (Codex, Cursor) and sessions without a terminal, so their commands still run. `~/.bashrc` puts `~/bin` and `~/.local/bin` on PATH first, so `ssh host uv ...` works too. If zsh is missing, the login stays in bash instead of disconnecting.

## Private files on the servers

On the servers every user's primary group is the directory-wide "domain users", so group permissions give access to everyone. Two settings keep files private:

- The home directory is `700` (set once per host by hand: `chmod 700 ~`; chezmoi doesn't manage it).
- `.zshenv` and `.bashrc` set `umask 077` on Linux, so new files and folders are owner-only.

To share one folder with one person, use ACLs instead of loosening `~`:

```sh
setfacl -m u:USER:x ~                # pass through ~ only (no listing)
setfacl -R -m u:USER:rX ~/some/dir   # read access (rwX to let them write)
setfacl -R -d -m u:USER:rX ~/some/dir  # same for files added later
setfacl -x u:USER ~                  # stop sharing (and -R -x on the folder)
```

A later `chmod 700 ~` resets the ACL mask and silently drops the pass-through; re-run the first line if sharing stops working. `getfacl ~` shows who has access.

## Everyday chezmoi

```sh
chezmoi update                  # pull the repo and apply
chezmoi edit --apply ~/.zshrc   # edit a managed file and apply it
chezmoi diff                    # preview what apply would change
chezmoi re-add                  # copy local edits of managed files back into the repo
chezmoi cd                      # open a shell in the repo, then use git as usual
```

To roll a machine back to the old setup: `chezmoi git checkout pre-starship && chezmoi apply` (and `checkout main` to return).
