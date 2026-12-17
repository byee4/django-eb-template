# .agent — agent hooks and policy

Enforcement shared by Claude Code, Codex and humans, so the rules in `AGENTS.md` are not just
advice.

| Piece | What it does | Wired into |
|---|---|---|
| `hooks/pre_tool_guard.py` | Denies or asks on risky commands and file access, from `policy.yaml` | `PreToolUse` in `.claude/settings.json` and `.codex/hooks.json` |
| `hooks/git_push.py` | Decides which `git push` commands may run | the guard |
| `hooks/post_edit_check.sh` | Lints or parses the file just edited; problems go back to the agent | `PostToolUse` |
| `hooks/stop_gate.sh` | The agent can't finish while `done.sh` fails (exit 2) | `Stop` |
| `policy.yaml` | deny / ask rules for paths and commands | the guard |
| `done.sh` | Definition of done, run by the Stop hook, CI and humans | Stop hook, CI |

Around it: `.claude/settings.json` (permission rules, Bash sandbox, hooks),
`.codex/hooks.json` (same hooks) and `.codex/rules/policy.rules` (Codex hooks can't ask, so
these rules make Codex prompt before the same commands the guard asks about; the guard runs
with `GUARD_ASK_MODE=codex` and leaves those commands to the rules). Codex runs project hooks
only after you trust the project and review the hooks in `/hooks`.

Ask rules cover outward or hard-to-undo actions only (merge, publish, release, discarding
uncommitted work, recursive deletes) plus edits to this control plane. Everything else is
left to Claude Code's auto mode and the sandboxes. `tests/test_agent_kit.py` fails if the
wiring breaks, the guard stops enforcing, or the Codex rules drift from `policy.yaml`.

GitHub: agents may commit, push feature branches to `origin`, open and update PRs, comment, file
issues and rerun CI. They ask before merging or approving a PR, pushing tags, deleting remote
branches, releasing, and changing repository settings. Pushing `main`, force-pushing and
skipping hooks are denied. In Claude Code's Manual mode every push still prompts. Protect `main`
on GitHub too (Settings > Rules), because the guard only sees commands typed in this project.

Limits: shell commands are matched by regex, so treat the guard as a tripwire, not a boundary.
It catches the common forms (including `git -C dir push`, `sh -c "git push …"` and shell access to `.env`), but the
real boundaries are Claude Code's Bash sandbox and permission rules and Codex's sandbox. Under
Codex the guard defers to `.codex/rules` only for plain single commands; compound commands,
pipes and expansions that need approval are stopped so the user can run them.

Denied and asked calls are logged to `logs/agent/audit.jsonl` (git-ignored); see which rules
fire most with `python3 scripts/agent_audit_report.py`.
