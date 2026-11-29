@AGENTS.md

## Claude Code specifics
- Hooks, permission rules and the Bash sandbox are in `.claude/settings.json`. Check with `/hooks`.
- `.claude/skills/<name>` are symlinks to `.agents/skills/<name>`; edit the canonical copy, and
  add a symlink when you add a skill.
