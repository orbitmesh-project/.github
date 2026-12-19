#!/usr/bin/env python3
"""
release.py - publishes a version: changelog, commit, tag, GitHub release, build workflows.

Flow (see the README):
  1. checks: right branch, clean tree, up to date with origin, green CI, free tag
  2. works out the version (automatic bump from the commits, or explicit)
  3. turns "## [Unreleased]" in CHANGELOG.md into "## [X.Y.Z] - date" (and recreates an empty Unreleased)
  4. commit "chore(release): vX.Y.Z", annotated tag, atomic push
  5. creates the GitHub release (text = the changelog section)
  6. starts the build/publish workflows on the tag (workflow_dispatch)

Standard library only. Settings come from the options or the RELEASE_* variables (action.yml).
--dry-run writes, commits and pushes nothing.
"""
import argparse
import datetime as dt
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from typing import List, Optional, Tuple

Version = Tuple[int, int, int]


class ReleaseError(Exception):
    """Expected error, with a message meant for the user."""


# --------------------------------------------------------------------------- commits

CC_RE = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)\n]+)\))?(?P<bang>!)?:\s+(?P<desc>\S.*)$")
BREAKING_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.M)
MINOR_TYPES = {"feat"}
PATCH_TYPES = {"fix", "security", "perf", "refactor", "revert", "deps"}
SECTION_OF = {"feat": "Added", "fix": "Fixed", "security": "Security", "perf": "Changed",
              "refactor": "Changed", "revert": "Changed", "deps": "Changed"}


@dataclass
class Commit:
    sha: str
    author: str
    subject: str
    body: str
    type: Optional[str]
    scope: Optional[str]
    desc: str
    breaking: bool

    @property
    def is_release(self) -> bool:
        return self.type == "chore" and self.scope == "release"


def parse_commit(sha: str, author: str, subject: str, body: str) -> Commit:
    m = CC_RE.match(subject)
    return Commit(
        sha=sha, author=author, subject=subject, body=body,
        type=m.group("type").lower() if m else None,
        scope=m.group("scope") if m else None,
        desc=m.group("desc") if m else subject,
        breaking=bool(m and m.group("bang")) or bool(BREAKING_RE.search(body)),
    )


def suggest_bump(commits: List[Commit], current: Version) -> Tuple[str, str]:
    """Returns (patch|minor|major|none, reason)."""
    if any(c.breaking for c in commits):
        return ("minor" if current[0] == 0 else "major"), "breaking change (!/BREAKING CHANGE)"
    if any(c.type in MINOR_TYPES for c in commits):
        n = sum(c.type in MINOR_TYPES for c in commits)
        return "minor", f"{n} feat"
    if any(c.type in PATCH_TYPES for c in commits):
        n = sum(c.type in PATCH_TYPES for c in commits)
        return "patch", f"{n} fix/security/perf/refactor/deps"
    return "none", "no feat/fix/security/perf/refactor/deps commit"


# --------------------------------------------------------------------------- versions

def fmt(v: Version) -> str:
    return ".".join(map(str, v))


def next_version(cur: Version, kind: str) -> Version:
    major, minor, patch = cur
    return {"major": (major + 1, 0, 0), "minor": (major, minor + 1, 0), "patch": (major, minor, patch + 1)}[kind]


def tag_version(tag: str, prefix: str) -> Optional[Version]:
    m = re.fullmatch(re.escape(prefix) + r"(\d+)\.(\d+)\.(\d+)", tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


# --------------------------------------------------------------------------- changelog

UNRELEASED_RE = re.compile(r"^##\s+\[?unreleased\]?\s*$", re.I)
H2_RE = re.compile(r"^##\s")
LINKDEF_RE = re.compile(r"^\[[^\]]+\]:\s*\S+")
H3_RE = re.compile(r"^###\s")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _has_content(lines: List[str]) -> bool:
    text = re.sub(r"<!--.*?-->", "", "\n".join(lines), flags=re.S)
    return any(l.strip() and not re.match(r"^#{3,}\s", l) for l in text.split("\n"))


def locate_unreleased(lines: List[str]) -> Tuple[int, int]:
    start = next((i for i, l in enumerate(lines) if UNRELEASED_RE.match(l)), None)
    if start is None:
        raise ReleaseError("CHANGELOG.md has no '## [Unreleased]' section. Add it under the introduction, "
                           "then note your changes in it.")
    in_fence, end = False, len(lines)
    for j in range(start + 1, len(lines)):
        if FENCE_RE.match(lines[j]):
            in_fence = not in_fence
        if not in_fence and (H2_RE.match(lines[j]) or LINKDEF_RE.match(lines[j])):
            end = j
            break
    return start, end


def _drop_empty_subsections(lines: List[str]) -> List[str]:
    pre, sections = [], []
    for l in lines:
        if H3_RE.match(l):
            sections.append([l, []])
        elif sections:
            sections[-1][1].append(l)
        else:
            pre.append(l)
    out = pre[:]
    for head, content in sections:
        if _has_content(content):
            out.append(head)
            out.extend(content)
    return out


def _strip_blank_edges(lines: List[str]) -> List[str]:
    a, b = 0, len(lines)
    while a < b and not lines[a].strip():
        a += 1
    while b > a and not lines[b - 1].strip():
        b -= 1
    return lines[a:b]


def _update_links(lines: List[str], version: str, new_tag: str, old_tag: Optional[str]) -> None:
    for i, l in enumerate(lines):
        m = re.match(r"^\[Unreleased\]:\s*(\S+)\s*$", l, re.I)
        if not m:
            continue
        mm = re.match(r"^(.*/compare/)(.+?)\.\.\.(\S+)$", m.group(1))
        if mm:
            base = mm.group(1)
            lines[i] = f"[Unreleased]: {base}{new_tag}...{mm.group(3)}"
            lines.insert(i + 1, f"[{version}]: {base}{old_tag}...{new_tag}" if old_tag
                         else f"[{version}]: {base.replace('/compare/', '/releases/tag/')}{new_tag}")
        return


def read_unreleased(text: str) -> List[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    start, end = locate_unreleased(lines)
    return lines[start + 1:end]


def release_changelog(text: str, version: str, date: str, new_tag: str, old_tag: Optional[str]) -> Tuple[str, str]:
    """Returns (new file text, release notes)."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    start, end = locate_unreleased(lines)
    body = lines[start + 1:end]
    if not _has_content(body):
        raise ReleaseError("The '## [Unreleased]' section of CHANGELOG.md is empty: note your changes first "
                           "(or ask for a draft with /changelog).")
    body = _strip_blank_edges(_drop_empty_subsections(body))
    new = lines[:start + 1] + ["", f"## [{version}] - {date}", ""] + body + [""] + lines[end:]
    _update_links(new, version, new_tag, old_tag)
    out = "\n".join(new)
    if not out.endswith("\n"):
        out += "\n"
    return out.replace("\n", eol), "\n".join(body) + "\n"


# --------------------------------------------------------------------------- git / gh

class Ctx:
    def __init__(self, cwd: str, env: dict, git_name: str, git_email: str):
        self.cwd = cwd
        self.env = dict(env)
        for k, v in (("NAME", git_name), ("EMAIL", git_email)):
            self.env[f"GIT_AUTHOR_{k}"] = v
            self.env[f"GIT_COMMITTER_{k}"] = v

    def git(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(["git", *args], cwd=self.cwd, env=self.env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if check and r.returncode != 0:
            raise ReleaseError(f"git {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
        return r.stdout.strip()

    def git_ok(self, *args: str) -> bool:
        return subprocess.run(["git", *args], cwd=self.cwd, env=self.env, capture_output=True).returncode == 0

    def gh(self, *args: str, check: bool = True) -> str:
        try:
            r = subprocess.run(["gh", *args], cwd=self.cwd, env=self.env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise ReleaseError("the `gh` command was not found")
        if check and r.returncode != 0:
            raise ReleaseError(f"gh {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
        return r.stdout.strip()


def latest_tag(ctx: Ctx, prefix: str) -> Tuple[Optional[str], Version]:
    best: Tuple[Optional[str], Version] = (None, (0, 0, 0))
    for t in ctx.git("tag", "--list").splitlines():
        v = tag_version(t.strip(), prefix)
        if v and (best[0] is None or v > best[1]):
            best = (t.strip(), v)
    return best


def commits_since(ctx: Ctx, tag: Optional[str], paths: Optional[List[str]] = None) -> List[Commit]:
    rng = [f"{tag}..HEAD"] if tag else []
    limit = ["--", *paths] if paths else []
    raw = ctx.git("log", *rng, "--no-merges", "--format=%H%x1f%an%x1f%s%x1f%b%x1e", *limit)
    out = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        sha, author, subject, body = (rec.split("\x1f") + ["", "", "", ""])[:4]
        out.append(parse_commit(sha.strip(), author, subject, body))
    return out


def ci_state(ctx: Ctx, repo: str, sha: str, run_id: str) -> Tuple[str, str]:
    """('ok'|'pending'|'failed'|'none', detail) for the commit, not counting this run."""
    pending, failed, total = [], [], 0
    out = ctx.gh("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--paginate",
                 "--jq", r'.check_runs[] | [.name, .status, (.conclusion // ""), (.details_url // "")] | @tsv')
    for line in out.splitlines():
        name, status, conclusion, url = (line.split("\t") + ["", "", "", ""])[:4]
        if run_id and f"/actions/runs/{run_id}/" in url:
            continue
        total += 1
        if status != "completed":
            pending.append(name)
        elif conclusion not in ("success", "skipped", "neutral"):
            failed.append(f"{name} ({conclusion})")
    st = ctx.gh("api", f"repos/{repo}/commits/{sha}/status", "--jq", r'[.total_count, .state] | @tsv', check=False)
    if st:
        count, _, state = st.partition("\t")
        if count.strip().isdigit() and int(count) > 0:
            total += 1
            if state == "pending":
                pending.append("commit status")
            elif state != "success":
                failed.append(f"commit status ({state})")
    if failed:
        return "failed", ", ".join(failed)
    if pending:
        return "pending", ", ".join(pending)
    return ("ok", f"{total} check(s)") if total else ("none", "no check on this commit")


# --------------------------------------------------------------------------- orchestration

def truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def parse_args(argv, env):
    e = env.get
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bump", default=e("RELEASE_BUMP") or "auto", choices=["auto", "patch", "minor", "major"])
    p.add_argument("--version", default=e("RELEASE_VERSION") or "", help="explicit version, e.g. 1.4.0 (takes precedence)")
    p.add_argument("--changelog", default=e("RELEASE_CHANGELOG") or "CHANGELOG.md")
    p.add_argument("--tag-prefix", default=e("RELEASE_TAG_PREFIX") if e("RELEASE_TAG_PREFIX") is not None else "v")
    p.add_argument("--branch", default=e("RELEASE_BRANCH") or "")
    p.add_argument("--dry-run", action="store_true", default=truthy(e("RELEASE_DRY_RUN", "false")))
    p.add_argument("--ci-check", default=e("RELEASE_CI_CHECK") or "required", choices=["required", "warn", "skip"])
    p.add_argument("--create-release", default=truthy(e("RELEASE_CREATE_RELEASE", "true")),
                   action=argparse.BooleanOptionalAction)
    p.add_argument("--dispatch", default=e("RELEASE_DISPATCH") or "", help="workflows to start on the tag, separated by commas or newlines")
    p.add_argument("--paths", default=e("RELEASE_PATHS") or "",
                   help="only count the commits that touch these paths (a monorepo component), separated by commas or newlines")
    p.add_argument("--bump-command", default=e("RELEASE_BUMP_COMMAND") or "",
                   help="shell command run before the commit, with $VERSION and $TAG; the files it changes are included")
    p.add_argument("--date", default=e("RELEASE_DATE") or "")
    p.add_argument("--git-name", default=e("RELEASE_GIT_NAME") or "github-actions[bot]")
    p.add_argument("--git-email", default=e("RELEASE_GIT_EMAIL") or "41898282+github-actions[bot]@users.noreply.github.com")
    p.add_argument("--skip-github", action="store_true", help="make no gh call (local tests)")
    p.add_argument("--repo-dir", default=".")
    return p.parse_args(argv)


def run(args, env) -> int:
    ctx = Ctx(os.path.abspath(args.repo_dir), env, args.git_name, args.git_email)
    warnings: List[str] = []
    github = not args.skip_github
    repo, run_id = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_RUN_ID", "")

    # 1. git guards
    if ctx.git("rev-parse", "--is-inside-work-tree", check=False) != "true":
        raise ReleaseError(f"{ctx.cwd} is not a git repository")
    branch = ctx.git("rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        raise ReleaseError("HEAD is detached: run the release from the default branch")
    if args.branch and branch != args.branch:
        raise ReleaseError(f"Started from '{branch}': a release is made from '{args.branch}' "
                           f"(pick that branch in \"Use workflow from\").")
    ctx.git("fetch", "--quiet", "--tags", "origin")
    if ctx.git("status", "--porcelain", "--untracked-files=no"):
        raise ReleaseError("The working tree has uncommitted changes.")
    head = ctx.git("rev-parse", "HEAD")
    remote_head = ctx.git("rev-parse", f"origin/{branch}", check=False)
    if not remote_head:
        raise ReleaseError(f"origin/{branch} was not found")
    if head != remote_head:
        ahead, behind = ctx.git("rev-list", "--left-right", "--count", f"HEAD...origin/{branch}").split()
        raise ReleaseError(f"'{branch}' is not up to date with origin ({ahead} commit(s) ahead, {behind} behind): "
                           "someone pushed in the meantime, run it again.")

    # 2. last tag, commits, version
    old_tag, cur = latest_tag(ctx, args.tag_prefix)
    if old_tag and not ctx.git_ok("merge-base", "--is-ancestor", old_tag, "HEAD"):
        raise ReleaseError(f"Tag {old_tag} is not an ancestor of HEAD: unexpected history.")
    paths = [x.strip() for x in re.split(r"[,\n]", args.paths) if x.strip()]
    commits = [c for c in commits_since(ctx, old_tag, paths) if not c.is_release]
    if not commits:
        raise ReleaseError(f"No commit since {old_tag or 'the beginning'}"
                           f"{' in ' + ', '.join(paths) if paths else ''}: nothing to publish.")
    suggestion, why = suggest_bump(commits, cur)
    unconventional = [c for c in commits if not c.type]
    if unconventional:
        warnings.append(f"{len(unconventional)} commit(s) without a feat:/fix:/security: prefix - they do not count "
                        "toward the suggested version.")

    if args.version:
        m = re.fullmatch(r"(?:" + re.escape(args.tag_prefix) + r")?(\d+)\.(\d+)\.(\d+)", args.version.strip())
        if not m:
            raise ReleaseError(f"Invalid explicit version: '{args.version}' (expected: 1.4.0)")
        new_v: Version = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if new_v <= cur:
            raise ReleaseError(f"Version {fmt(new_v)} must be greater than the last one ({fmt(cur)}).")
        how = "explicit"
    elif args.bump == "auto":
        if suggestion == "none":
            raise ReleaseError(f"Bump 'auto' is not possible: {why}. Choose patch, minor or major.")
        new_v, how = next_version(cur, suggestion), f"auto ({suggestion}: {why})"
    else:
        new_v, how = next_version(cur, args.bump), f"{args.bump} chosen"
        if suggestion != "none" and suggestion != args.bump:
            warnings.append(f"The commits suggest '{suggestion}' ({why}); you chose '{args.bump}'.")
    version, tag = fmt(new_v), f"{args.tag_prefix}{fmt(new_v)}"
    if ctx.git("rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False):
        raise ReleaseError(f"Tag {tag} already exists.")

    # 3. changelog
    cl_path = os.path.join(ctx.cwd, args.changelog)
    if not os.path.isfile(cl_path):
        raise ReleaseError(f"{args.changelog} was not found.")
    with open(cl_path, encoding="utf-8", newline="") as f:
        old_text = f.read()
    date = args.date or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    new_text, notes = release_changelog(old_text, version, date, tag, old_tag)

    # 4. CI
    ci_line = "not checked"
    if github and args.ci_check != "skip":
        if not repo:
            warnings.append("GITHUB_REPOSITORY is missing: CI not checked.")
        else:
            state, detail = ci_state(ctx, repo, head, run_id)
            ci_line = f"{state} - {detail}"
            if state in ("failed", "pending"):
                msg = f"CI {'failed' if state == 'failed' else 'still running'} on {head[:7]}: {detail}."
                if args.ci_check == "required" and not args.dry_run:
                    raise ReleaseError(msg + " Wait for a green CI, or run again with ci-check=warn.")
                warnings.append(msg + (" (would block a real release)" if args.ci_check == "required" else ""))
            elif state == "none":
                warnings.append("No CI ran on this commit: nothing says it is sound.")

    # 5. plan
    plan = render_plan(old_tag, tag, how, commits, args, ci_line, warnings, notes)
    print(plan)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(plan + "\n")
    if args.dry_run:
        print("\nDry run: nothing was written, committed or pushed.")
        set_outputs(env, version, tag, "")
        return 0

    # 6. execution
    notes_file = os.path.join(env.get("RUNNER_TEMP") or ctx.cwd, "release-notes.md") if args.create_release else ""
    start_sha = head
    try:
        with open(cl_path, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
        if args.bump_command:
            r = subprocess.run(args.bump_command, shell=True, cwd=ctx.cwd,
                               env={**ctx.env, "VERSION": version, "TAG": tag})
            if r.returncode != 0:
                raise ReleaseError(f"The bump command failed (exit code {r.returncode}).")
        ctx.git("add", "-A")
        ctx.git("commit", "--quiet", "-m", f"chore(release): {tag}")
        ctx.git("tag", "-a", tag, "-m", tag)
        ctx.git("push", "--atomic", "origin", f"HEAD:refs/heads/{branch}", f"refs/tags/{tag}")
    except ReleaseError:
        ctx.git("tag", "-d", tag, check=False)
        ctx.git("reset", "--hard", start_sha, check=False)
        raise
    print(f"\nPushed: {branch} + {tag}")

    if github and args.create_release:
        with open(notes_file, "w", encoding="utf-8") as f:
            f.write(notes)
        try:
            ctx.gh("release", "create", tag, "--title", tag, "--notes-file", notes_file, "--verify-tag")
        except ReleaseError as e:
            raise ReleaseError(f"Tag {tag} is pushed but the GitHub release could not be created: {e}. "
                               f"Create it by hand (gh release create {tag}).")
        print(f"GitHub release {tag} created.")
    if github:
        for wf in [w.strip() for w in re.split(r"[,\n]", args.dispatch) if w.strip()]:
            try:
                ctx.gh("workflow", "run", wf, "--ref", tag)
            except ReleaseError as e:
                raise ReleaseError(f"Tag {tag} is pushed but {wf} could not be started: {e}. "
                                   f"Start it again: gh workflow run {wf} --ref {tag}")
            print(f"Workflow {wf} started on {tag}.")
    set_outputs(env, version, tag, notes_file)
    return 0


def render_plan(old_tag, tag, how, commits, args, ci_line, warnings, notes) -> str:
    groups = {}
    skipped = 0
    for c in commits:
        sec = ("Breaking" if c.breaking else None) or SECTION_OF.get(c.type or "")
        if sec:
            groups.setdefault(sec, []).append(c)
        elif c.type:
            skipped += 1
        else:
            groups.setdefault("No prefix", []).append(c)
    out = [f"## {'Dry run of ' if args.dry_run else ''}release {tag}", "",
           f"- Previous version: `{old_tag or 'none'}` -> **`{tag}`** - bump {how}",
           f"- Commits since: {len(commits)}", f"- CI: {ci_line}", f"- Changelog: `{args.changelog}`"]
    if args.dispatch.strip():
        out.append(f"- Workflows started after the tag: {args.dispatch.strip().replace(chr(10), ', ')}")
    if args.bump_command:
        out.append(f"- Bump command: `{args.bump_command}`")
    if args.paths.strip():
        out.append(f"- Commits limited to: {', '.join(x.strip() for x in re.split(r'[,\n]', args.paths) if x.strip())}")
    out.append(f"- GitHub release: {'yes' if args.create_release else 'no (handled by your workflows)'}")
    for w in warnings:
        out.append(f"- Warning: {w}")
    out += ["", "### Commits"]
    for sec in ("Breaking", "Security", "Added", "Changed", "Fixed", "No prefix"):
        for c in groups.get(sec, []):
            out.append(f"- **{sec}** {c.sha[:7]} {c.subject}")
    if skipped:
        out.append(f"- _{skipped} docs/test/ci/chore/build commit(s), left out of the changelog_")
    out += ["", "### Release text", "", notes.rstrip(), ""]
    return "\n".join(out)


def set_outputs(env, version, tag, notes_file) -> None:
    path = env.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"version={version}\ntag={tag}\nnotes-file={notes_file}\n")


def main(argv=None, env=None) -> int:
    env = dict(os.environ if env is None else env)
    try:
        return run(parse_args(argv, env), env)
    except ReleaseError as e:
        print(f"::error::{e}" if env.get("GITHUB_ACTIONS") else f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
