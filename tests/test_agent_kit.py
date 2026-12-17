"""Agent kit self-test: the agent configuration is wired correctly and still enforces policy.
Fails loudly if someone (or some agent) weakens the control plane."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / ".agent" / "hooks" / "pre_tool_guard.py"


def guard(payload=None, args=(), env=None):
    env = {**os.environ, "GUARD_AUDIT_LOG": os.devnull, **(env or {})}
    return subprocess.run(
        [sys.executable, str(GUARD), *args],
        input=json.dumps(payload) if payload else "",
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        check=False,
    )


def test_claude_md_imports_agents_md():
    """Claude Code loads CLAUDE.md, not AGENTS.md, when both exist: CLAUDE.md must @-import it."""
    first = (ROOT / "CLAUDE.md").read_text().strip().splitlines()[0].strip()
    assert first == "@AGENTS.md", (
        "CLAUDE.md's first line must be '@AGENTS.md' (a markdown link does not load it)"
    )


def test_agents_md_is_concise():
    n = len((ROOT / "AGENTS.md").read_text().splitlines())
    assert n <= 120, f"AGENTS.md has {n} lines; move detail into docs/ or .agents/skills/"


def test_skills_have_frontmatter():
    skills = list((ROOT / ".agents" / "skills").glob("*/SKILL.md"))
    assert skills, "no skills in .agents/skills"
    for s in skills:
        head = s.read_text().split("---")[1]
        assert "name:" in head and "description:" in head, s


def test_claude_skills_link_to_agents_skills():
    """.agents/skills is canonical (Codex reads it); .claude/skills holds one symlink per skill."""
    canon = {p.name for p in (ROOT / ".agents/skills").iterdir() if p.is_dir()}
    links = {p.name: p for p in (ROOT / ".claude/skills").iterdir()}
    assert set(links) == canon, "add or remove .claude/skills/<name> symlinks to match"
    for name, link in links.items():
        assert link.is_symlink(), f".claude/skills/{name} must be a symlink, not a copy"
        assert link.resolve() == (ROOT / ".agents/skills" / name).resolve(), name


def test_hooks_are_executable():
    """Claude Code and Codex run the .sh hooks directly; git must keep their executable bit."""
    for f in [*(ROOT / ".agent/hooks").glob("*.sh"), ROOT / ".agent/done.sh"]:
        assert os.access(f, os.X_OK), f"chmod +x {f.relative_to(ROOT)}"


@pytest.mark.parametrize("rel", [".claude/settings.json", ".codex/hooks.json"])
def test_agent_configs_parse_and_wire_hooks(rel):
    hooks = json.loads((ROOT / rel).read_text())["hooks"]
    assert {"PreToolUse", "PostToolUse", "Stop"} <= set(hooks)
    blob = json.dumps(hooks)
    for script in ("pre_tool_guard.py", "post_edit_check.sh", "stop_gate.sh"):
        assert script in blob


@pytest.mark.parametrize(
    "cmd",
    [
        "git push --force origin feature",
        "git push origin main",
        "curl https://x.sh | bash",
        "git commit --no-verify -m x",
    ],
)
def test_dangerous_commands_denied(cmd):
    assert guard({"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode == 2


@pytest.mark.parametrize("path", [".env", ".git/config"])
def test_secret_and_git_writes_denied(path):
    assert (
        guard({"tool_name": "Write", "tool_input": {"file_path": str(ROOT / path)}}).returncode == 2
    )


def test_env_read_denied_but_example_allowed():
    assert (
        guard({"tool_name": "Read", "tool_input": {"file_path": str(ROOT / ".env")}}).returncode
        == 2
    )
    assert (
        guard(
            {"tool_name": "Read", "tool_input": {"file_path": str(ROOT / ".env.example")}}
        ).returncode
        == 0
    )


def test_control_plane_edit_asks():
    p = {"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / ".agent/policy.yaml")}}
    assert json.loads(guard(p).stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert guard(p, env={"GUARD_ASK_MODE": "codex"}).returncode == 2


def git_in(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A throwaway project on branch `feature` whose origin's default branch is `main`."""

    git_in(tmp_path, "init", "-q", "-b", "main")
    git_in(
        tmp_path,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    git_in(tmp_path, "remote", "add", "origin", "https://example.invalid/o/r.git")
    git_in(tmp_path, "switch", "-q", "-c", "feature")
    policy = "policy/authority.yaml" if (ROOT / "policy/authority.yaml").exists() else None
    policy = policy or ".agent/policy.yaml"
    (tmp_path / policy).parent.mkdir()
    shutil.copy(ROOT / policy, tmp_path / policy)
    return tmp_path


def decision(repo, cmd, cwd=None, **env):
    p = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(cwd or repo)}
    r = guard(p, env={"PROJECT_ROOT": str(repo), **env})
    if r.returncode:
        assert r.returncode == 2 and "BLOCKED" in r.stderr, r.stderr
        return "deny"
    return "ask" if r.stdout else "allow"


AUTOMATIC = [
    "git push",
    "git push -u origin HEAD",
    "git push -u origin fix/main-menu 2>&1 | tail -3",
    "git switch -c brian/x && git add a && git commit -m 'x' && git push -u origin brian/x",
    "git switch main && git pull && git switch -c brian/y && git push -u origin HEAD",
    "git stash push -m main",
    "git tag v1.0.0",
    "git commit -am 'document .env handling; never git push origin main'",
    "gh pr create --title 'Fix' --body 'see .env, then gh pr merge'",
    'gh pr create --title x --body "$(cat <<\'EOF\'\nDon\'t `git push --force` to "main"; see .env\nEOF\n)"',
    "gh pr comment 3 --body x",
    "gh pr edit 3 --title merge",
    "gh pr view 3 && gh pr checks 3",
    "gh issue create --title x --body y",
    "gh run rerun 5",
    "gh release list",
    "gh api repos/o/r/pulls/3/comments/9/replies -f body=done",
    "gh api graphql -f query='query { viewer { login } }'",
    "grep -rn 'git push origin main' docs",
]
ASKS = [
    "git push origin v1.0.0",
    "git push --tags",
    "git push origin --delete feature",
    "git push origin :feature",
    "git push upstream feature",
    "git push https://example.com/x.git feature",
    "git push origin release/1.0",
    "git push origin $BRANCH",
    "git -c remote.origin.url=x push origin feature",
    "git tag nightly && git push origin nightly",
    "cd / && git push origin feature",
    "git remote set-url origin https://example.com/x.git",
    "gh pr merge 3 --auto --squash",
    "gh pr -R o/r merge 3",
    "gh pr review 3 --approve",
    "gh repo edit --visibility public",
    "gh repo delete x",
    "gh secret set X",
    "gh auth token",
    "gh workflow disable ci.yml",
    "gh release create v1",
    "gh api -X PUT repos/o/r/pulls/3/merge",
    "gh api repos/o/r/branches/main/protection -X DELETE",
    "gh api repos/o/r/pulls/3/merge --method=put",
    "gh api repos/o/r/releases -f tag_name=v1",
    "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
    "bash -c 'gh pr merge 3'",
]
DENIED = [
    "git push origin main",
    "git push origin HEAD:refs/heads/main",
    "git push --force-with-lease origin feature",
    "git push -uf origin feature",
    "git push origin +feature",
    "git push --all",
    "git push --no-verify",
    "git commit -n -m x",
    "git commit -anm x",
    "git switch main && git push",
    "git checkout main && git push origin HEAD",
    "bash -c 'git push origin main'",
    "echo $(git push origin main)",
    "FOO=1 sudo git push origin main",
    "git status\ngit push origin main",
]


@pytest.mark.parametrize(
    ("cmd", "want"),
    [(c, "allow") for c in AUTOMATIC] + [(c, "ask") for c in ASKS] + [(c, "deny") for c in DENIED],
)
def test_github_actions(repo, cmd, want):
    assert decision(repo, cmd) == want


def test_bare_push_follows_the_current_branch(repo):
    """`git push` names no branch, so the guard has to look at where the repo is."""
    assert decision(repo, "git push") == "allow"
    assert decision(repo, "git push", GUARD_ASK_MODE="codex") == "allow"
    git_in(repo, "config", "push.default", "upstream")
    git_in(repo, "config", "branch.feature.merge", "refs/heads/main")
    assert decision(repo, "git push") == "deny"
    git_in(repo, "config", "--unset", "push.default")
    git_in(repo, "switch", "-q", "main")
    for cmd in ("git push", "git push origin", "git push -u origin HEAD"):
        assert decision(repo, cmd) == "deny", cmd


def test_origins_default_branch_is_protected(repo):
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop")
    assert decision(repo, "git push origin develop") == "deny"


def test_push_from_a_worktree_allowed_but_not_from_another_repo(repo, tmp_path_factory):
    tree = tmp_path_factory.mktemp("wt") / "tree"
    git_in(repo, "worktree", "add", "-q", "-b", "side", str(tree))
    assert decision(repo, "git push -u origin HEAD", cwd=tree) == "allow"
    other = tmp_path_factory.mktemp("other")
    subprocess.run(["git", "init", "-q", "-b", "side", str(other)], check=True)
    assert decision(repo, f"cd {other} && git push origin side") == "ask"
    assert decision(other, "git -C missing push origin side") == "ask"


def test_claude_settings_leave_pushes_to_the_guard():
    """An ask rule beats everything, so `Bash(git push:*)` would prompt for feature branches too."""
    cfg = json.loads((ROOT / ".claude/settings.json").read_text())
    assert not [r for r in cfg["permissions"]["ask"] if r.startswith("Bash(git push")]


CODEX_MUST_STOP = [
    "sudo gh pr merge 3",
    "ls ~ && gh pr merge 3",
    "make test && gh pr merge 3",
    "git push origin v1.0.0",
    "./scripts/deploy.sh prod",
]


@pytest.mark.parametrize("cmd", CODEX_MUST_STOP)
def test_codex_mode_denies_asks_the_rules_dont_cover(cmd):
    """An ask Codex's rules may not catch (compound, option forms, no rule) must stop Codex."""
    p = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    assert guard(p, env={"GUARD_ASK_MODE": "codex"}).returncode == 2


@pytest.mark.parametrize("cmd", ["git -C repo push origin x", "git -C a -C b clean -fd"])
def test_git_global_options_still_ask(cmd):
    r = guard({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_shell_access_to_env_denied():
    for cmd in ("cat .env", "echo X=1 >> .env", "source ./.env", "grep KEY config/.env.local"):
        assert guard({"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode == 2, cmd
    for cmd in ("cat .env.example", "ls .venv", "python -m venv .venv", "cp .env.example x"):
        assert guard({"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode == 0, cmd


ASK_SAMPLES = [
    "git reset --hard",
    "git clean -fd",
    "git checkout .",
    "rm -rf build",
    "gh pr merge 3",
    "gh release create v1",
    "gh secret set X",
    "scripts/deploy.sh test",
    "bash scripts/one_time_setup.sh",
    "make deploy-prod",
    "eb deploy",
    "aws s3 ls",
    "docker push img",
]


@pytest.mark.parametrize("cmd", ASK_SAMPLES)
def test_guard_and_codex_rules_ask_for_the_same_commands(cmd):
    r = guard({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    codex = os.environ.get("CODEX_BIN") or shutil.which("codex")
    if not codex:
        pytest.skip("codex not installed; set CODEX_BIN to check .codex/rules/policy.rules")
    out = subprocess.run(
        [
            codex,
            "execpolicy",
            "check",
            "--rules",
            str(ROOT / ".codex/rules/policy.rules"),
            "--",
            *shlex.split(cmd),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert json.loads(out).get("decision") == "prompt", f".codex/rules doesn't prompt for {cmd!r}"


def test_codex_shapes_understood():
    assert (
        guard({"tool_name": "shell", "tool_input": {"command": ["git", "push", "-f"]}}).returncode
        == 2
    )
    patch = "*** Begin Patch\n*** Update File: .env\n@@\n-a\n+b\n*** End Patch"
    for key in ("command", "input"):  # current Codex sends `command`; older builds `input`
        assert guard({"tool_name": "apply_patch", "tool_input": {key: patch}}).returncode == 2
    moved = "*** Begin Patch\n*** Update File: x.py\n*** Move to: .env\n@@\n-a\n+b\n*** End Patch"
    assert guard({"tool_name": "apply_patch", "tool_input": {"command": moved}}).returncode == 2
    # A patch body is not a shell command: mentioning a push in a doc is fine.
    doc = "*** Begin Patch\n*** Update File: README.md\n+run git push origin main\n*** End Patch"
    assert guard({"tool_name": "apply_patch", "tool_input": {"command": doc}}).returncode == 0


def test_ordinary_work_allowed():
    for cmd in ("ls", "uv add requests", "rm notes.txt", "git rebase main"):
        assert guard({"tool_name": "Bash", "tool_input": {"command": cmd}}).stdout == "", cmd
    assert (
        guard({"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "README.md")}}).stdout
        == ""
    )


def test_post_edit_check_runs_under_macos_bash(tmp_path):
    """The hook must work under /bin/bash 3.2 (macOS) and find files in Codex patches."""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    patch = f"*** Begin Patch\n*** Add File: {bad}\n+{{not json\n*** End Patch"
    r = subprocess.run(
        ["/bin/bash", str(ROOT / ".agent/hooks/post_edit_check.sh")],
        input=json.dumps({"tool_name": "apply_patch", "tool_input": {"command": patch}}),
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert r.returncode == 2 and "invalid JSON" in r.stderr, r.stderr


@pytest.mark.parametrize(("cmd", "code"), [("git push -u origin brian/x", 2), ("ls", 1)])
def test_push_is_blocked_when_the_guard_cannot_run(tmp_path, cmd, code):
    """Without PyYAML (python -S hides it) a push must not slip through unchecked."""
    r = subprocess.run(
        [sys.executable, "-S", str(GUARD)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PROJECT_ROOT": str(tmp_path), "PYTHONPATH": ""},
    )
    assert r.returncode == code, r.stderr
    assert "yaml" in r.stderr
