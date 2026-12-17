"""Decide whether the `git push` in a shell command may run without a human.

Used by pre_tool_guard.py. Allowed: a plain push of a feature branch to this repo's `origin`.
Denied: pushing a protected branch, forcing, or skipping hooks. Asks: tags, deletes, other remotes
or repositories, and any push it can't read with confidence. It reads command text, so it catches
mistakes, not evasion: branch protection on GitHub is the real boundary for `main`.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import subprocess

RANK = {"allow": 0, "ask": 1, "deny": 2}
DATA_PROGRAMS = {"echo", "printf", "grep", "rg", "gh"}  # their arguments are text, not commands
SAFE_FLAGS = {
    "-u", "--set-upstream", "-v", "--verbose", "-q", "--quiet", "--progress", "--porcelain",
    "--atomic", "--thin", "--no-thin", "--no-force", "--no-tags", "-4", "-6",
}  # fmt: skip
QUOTED = r"(?:[^;&|\n\"'`$]|'[^']*'|\"[^\"$`]*\")*?\s"
MESSAGE_FLAG = (
    rf"((?:\bgit\s{QUOTED}(?:-[a-z]*m|--message)"
    rf"|\bgh\s{QUOTED}(?:-b|-t|-n|--body|--title|--notes|--subject))(?:\s+|=))"
)


def scrub(cmd: str) -> str:
    """Replace commit messages and PR/issue text with MSG, so rules don't match on prose.

    Only literal text goes: single quotes, double quotes without $ or backticks, and
    "$(cat <<'EOF' ... EOF)". Anything the shell would expand stays and is checked.
    """
    heredoc = r"\"\$\(cat <<-?\s*'(\w+)'\n(?:.*?\n)?\s*\1\n?\s*\)\""
    cmd = re.sub(heredoc, "'MSG'", cmd, flags=re.DOTALL)
    literal = r"(?:'(?!MSG')[^']*'|\"(?:[^\"\\$`]|\\.)*\")"
    while True:
        new = re.sub(MESSAGE_FLAG + literal, r"\1'MSG'", cmd)
        if new == cmd:
            return cmd
        cmd = new


def segments(cmd: str) -> list[list[str]]:
    """Split a command line into simple commands. Raises ValueError on unbalanced quotes."""
    cmd = cmd.replace("\\\n", " ")
    cmd = re.sub(r"[\d&]?>>?\s*(&\d|/dev/null)", " ", cmd)
    lex = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    out: list[list[str]] = [[]]
    for token in lex:
        if token and set(token) <= set("();<>|&\n"):
            out.append([])
        else:
            out[-1].append(token)
    return [s for s in out if s]


def git(cwd: str | None, *args: str) -> str:
    if cwd is None:
        return ""
    try:
        r = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_id(cwd: str | None) -> str:
    """The shared .git directory, so a linked worktree counts as the same repository."""
    common = git(cwd, "rev-parse", "--git-common-dir")
    return os.path.realpath(os.path.join(cwd or "", common)) if common else ""


class PushPolicy:
    def __init__(self, root: str, protected: list[str], ask_branches: list[str]):
        self.root, self.protected, self.ask_branches = root, protected, ask_branches

    def decide(self, cmd: str, cwd: str | None) -> tuple[str, str]:
        """The strictest decision over every `git push` in `cmd` (already scrubbed)."""
        worst = ("allow", "")

        def add(d: tuple[str, str]) -> None:
            nonlocal worst
            if RANK[d[0]] > RANK[worst[0]]:
                worst = d

        for pair in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", cmd):
            add(self.decide(pair[0] or pair[1], cwd))
        try:
            segs = segments(cmd)
        except ValueError:
            if re.search(r"\bgit\b.*\bpush\b", cmd, re.DOTALL):
                add(("ask", "can't parse the command around this git push"))
            return worst

        branch: str | None = None  # set when this command line switches branch before pushing
        new_tags = False
        for seg in segs:
            prog = os.path.basename(seg[0])
            if prog in DATA_PROGRAMS:
                continue
            if prog in {"cd", "pushd"}:
                target = os.path.expanduser(seg[1]) if len(seg) == 2 else "-"
                usable = cwd is not None and target != "-" and "$" not in target
                cwd, branch = (os.path.join(cwd, target) if usable else None), None
                continue
            at = next((i for i, t in enumerate(seg) if os.path.basename(t) == "git"), None)
            if at is None:
                for token in seg[1:]:  # sh -c "...", eval "..."
                    if re.search(r"\bgit\s", token):
                        add(self.decide(token, cwd))
                continue
            args, where, odd = seg[at + 1 :], cwd, False
            while args and args[0].startswith("-"):
                if args[0] == "-C" and len(args) > 1:
                    where = os.path.join(where, args[1]) if where is not None else None
                    args = args[2:]
                elif args[0] in {"--no-pager", "-P"}:
                    args = args[1:]
                else:  # -c, --git-dir, ...: can change what a push does
                    odd, args = (
                        True,
                        args[2 if args[0] in {"-c", "--git-dir", "--work-tree"} else 1 :],
                    )
            if not args:
                continue
            sub, args = args[0], args[1:]
            if sub in {"switch", "checkout"}:
                branch = self.switched(sub, args, where, branch)
            elif sub == "tag":
                new_tags = True
            elif sub == "push":
                if odd:
                    add(("ask", "git push with global git options"))
                add(self.push(args, where, branch, new_tags))
        return worst

    @staticmethod
    def switched(sub: str, args: list[str], cwd: str | None, branch: str | None) -> str | None:
        """The branch this command line will be on after `git switch/checkout args`."""
        for i, a in enumerate(args[:-1]):
            if a in {"-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan"}:
                return args[i + 1]
        if len(args) == 1:
            if args[0] == "-":
                return "$unknown"
            if sub == "switch" or git(cwd, "rev-parse", "-q", "--verify", f"refs/heads/{args[0]}"):
                return args[0]
        return branch

    def push(
        self, args: list[str], cwd: str | None, branch: str | None, new_tags: bool
    ) -> tuple[str, str]:
        asks: list[str] = []
        words: list[str] = []
        deleting = False
        it = iter(args)
        for a in it:
            short = a[1:] if re.fullmatch(r"-[A-Za-z]+", a) else ""
            if a.startswith("--force") or "f" in short:
                return "deny", "force-push rewrites shared history; add a commit or merge instead"
            if a == "--no-verify":
                return "deny", "git push --no-verify skips the repo's checks"
            if a in {"--all", "--branches", "--mirror"}:
                return "deny", f"git push {a} also pushes protected branches"
            if a in {"--dry-run"} or short == "n":
                return "allow", ""
            if a == "--delete" or "d" in short:
                deleting = True
            elif a in {"-o", "--push-option"}:
                next(it, None)
            elif a in SAFE_FLAGS or (short and set(short) <= set("uvq")):
                pass
            elif a.startswith("-"):
                asks.append(f"git push {a}")
            else:
                words.append(a)

        remote, refs = (words[0] if words else None), words[1:]
        if remote not in (None, "origin"):
            asks.append(f"pushing to {remote!r}, not origin")
        here = repo_id(cwd)
        if not here or here != repo_id(self.root):
            asks.append("pushing from outside this repository")
        current = branch or git(cwd, "symbolic-ref", "-q", "--short", "HEAD") or "$unknown"
        if not refs:
            refs = [self.default_destination(cwd, current, asks)]

        head = git(cwd, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
        protected = [*self.protected, *([head.split("/", 1)[1]] if "/" in head else [])]
        if "tag" in refs[:-1]:
            asks.append("pushing a tag")
        for ref in refs:
            if ref.startswith("+"):
                return "deny", f"{ref} is a force-push"
            src, _, dst = ref.partition(":")
            if ":" in ref and not src:
                deleting = True
            dst = dst or src
            if dst in {"HEAD", "@"}:
                dst = current
            name = re.sub(r"^(refs/)?heads/", "", dst)
            if name in protected:
                return (
                    "deny",
                    f"pushing to {name} is forbidden: push a feature branch and open a PR",
                )
            if not name or re.search(r"[$`*?\[]", name):
                asks.append(
                    "can't tell which branch this pushes; name it: git push -u origin <branch>"
                )
            elif any(fnmatch.fnmatch(name, p) for p in self.ask_branches):
                asks.append(f"{name} looks like a deploy or release branch")
            elif (
                new_tags
                or name.startswith(("refs/tags/", "tags/"))
                or re.match(r"v?\d+\.\d+", name)
                or git(cwd, "rev-parse", "-q", "--verify", f"refs/tags/{name}")
            ):
                asks.append(f"pushing a tag ({name})")
        if deleting:
            asks.append("deleting a remote branch or tag")
        return ("ask", "; ".join(asks)) if asks else ("allow", "")

    @staticmethod
    def default_destination(cwd: str | None, current: str, asks: list[str]) -> str:
        """Where `git push` with no branch named goes, given the repo's push settings."""

        def config(key: str) -> str:
            return git(cwd, "config", "--get", key)

        remote = (
            config(f"branch.{current}.pushRemote")
            or config("remote.pushDefault")
            or config(f"branch.{current}.remote")
        )
        if remote not in {"", "origin"} or config("remote.origin.push"):
            asks.append("this repo's git settings send pushes somewhere else")
        mode = config("push.default")
        if mode == "matching":
            asks.append("push.default=matching pushes every branch")
        if mode in {"upstream", "tracking"}:
            return config(f"branch.{current}.merge") or current
        return current
