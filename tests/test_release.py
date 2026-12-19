import io, json, os, stat, subprocess, sys, tempfile, textwrap, unittest
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "actions", "release"))
import release as R  # noqa: E402

CHANGELOG = textwrap.dedent("""\
    # Changelog

    Intro text.

    ## [Unreleased]

    ### Added
    - **A thing.** It does stuff.

    ### Fixed

    ### Security
    - **Masked.** Details.

    ## [1.0.0] - 2026-01-01

    ### Added
    - first
    """)

FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_GH_LOG"], "a").write(json.dumps(a) + "\\n")
if a[:1] == ["api"] and "check-runs" in a[1]:
    print(os.environ.get("FAKE_GH_CHECKRUNS", ""))
elif a[:1] == ["api"] and a[1].endswith("/status"):
    print(os.environ.get("FAKE_GH_STATUS", ""))
elif a[:2] == ["release", "create"] and os.environ.get("FAKE_GH_FAIL_RELEASE"):
    sys.stderr.write("boom"); sys.exit(1)
'''


def sh(*args, cwd, env=None):
    e = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
         "GIT_COMMITTER_EMAIL": "t@t", **(env or {})}
    r = subprocess.run(args, cwd=cwd, env=e, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


class Pure(unittest.TestCase):
    def test_parse_and_suggest(self):
        c = lambda s, b="": R.parse_commit("a" * 40, "x", s, b)
        self.assertEqual(c("feat(ui): add x").type, "feat")
        self.assertEqual(c("feat(ui): add x").scope, "ui")
        self.assertIsNone(c("Bump version to 1.1.1").type)
        self.assertIsNone(c("fix pipeline").type)
        self.assertTrue(c("feat!: drop y").breaking)
        self.assertTrue(c("fix: z", "BREAKING CHANGE: nope").breaking)
        self.assertTrue(c("chore(release): v1.0.0").is_release)
        self.assertEqual(R.suggest_bump([c("fix: a"), c("feat: b")], (1, 2, 3))[0], "minor")
        self.assertEqual(R.suggest_bump([c("security: a")], (1, 2, 3))[0], "patch")
        self.assertEqual(R.suggest_bump([c("docs: a"), c("ci: b")], (1, 2, 3))[0], "none")
        self.assertEqual(R.suggest_bump([c("feat!: a")], (1, 2, 3))[0], "major")
        self.assertEqual(R.suggest_bump([c("feat!: a")], (0, 2, 3))[0], "minor")
        self.assertEqual(R.suggest_bump([c("Update stuff")], (1, 0, 0))[0], "none")

    def test_versions(self):
        self.assertEqual(R.next_version((1, 2, 3), "major"), (2, 0, 0))
        self.assertEqual(R.next_version((1, 2, 3), "minor"), (1, 3, 0))
        self.assertEqual(R.next_version((1, 2, 3), "patch"), (1, 2, 4))
        self.assertEqual(R.tag_version("v1.13.0", "v"), (1, 13, 0))
        self.assertIsNone(R.tag_version("1.13.0", "v"))
        self.assertIsNone(R.tag_version("v1.13.0-rc1", "v"))
        self.assertEqual(R.tag_version("server-v1.6.4", "server-v"), (1, 6, 4))
        self.assertIsNone(R.tag_version("edge-v1.2.1", "server-v"))
        self.assertEqual(R.tag_version("1.13.0", ""), (1, 13, 0))

    def test_changelog_transform(self):
        new, notes = R.release_changelog(CHANGELOG, "1.1.0", "2026-12-19", "v1.1.0", "v1.0.0")
        self.assertIn("## [Unreleased]\n\n## [1.1.0] - 2026-12-19\n\n### Added\n- **A thing.** It does stuff.\n\n### Security",
                      new)
        self.assertNotIn("### Fixed", new)  # empty subsection removed
        self.assertIn("\n## [1.0.0] - 2026-01-01\n", new)
        self.assertTrue(new.startswith("# Changelog\n\nIntro text.\n"))
        self.assertTrue(new.endswith("- first\n"))
        self.assertEqual(notes, "### Added\n- **A thing.** It does stuff.\n\n### Security\n- **Masked.** Details.\n")

    def test_changelog_errors(self):
        with self.assertRaises(R.ReleaseError):
            R.release_changelog("# Changelog\n\n## [1.0.0] - x\n- a\n", "1.1.0", "d", "v1.1.0", "v1.0.0")
        empty = "# C\n\n## [Unreleased]\n\n### Added\n\n### Fixed\n\n## [1.0.0] - x\n- a\n"
        with self.assertRaises(R.ReleaseError):
            R.release_changelog(empty, "1.1.0", "d", "v1.1.0", "v1.0.0")
        comment_only = "# C\n\n## [Unreleased]\n\n<!-- todo -->\n\n## [1.0.0] - x\n- a\n"
        with self.assertRaises(R.ReleaseError):
            R.release_changelog(comment_only, "1.1.0", "d", "v1.1.0", "v1.0.0")

    def test_changelog_variants(self):
        # unreleased as the last section + intro prose without subsections
        t = "# C\n\n## [unreleased]\n\nA summary paragraph.\n\n- **x** y\n"
        new, notes = R.release_changelog(t, "2.0.0", "d", "v2.0.0", None)
        self.assertEqual(new, "# C\n\n## [unreleased]\n\n## [2.0.0] - d\n\nA summary paragraph.\n\n- **x** y\n")
        self.assertEqual(notes, "A summary paragraph.\n\n- **x** y\n")
        # CRLF preserved
        new, _ = R.release_changelog(CHANGELOG.replace("\n", "\r\n"), "1.1.0", "d", "v1.1.0", "v1.0.0")
        self.assertNotIn("\r\r", new)
        self.assertEqual(new.count("\r\n"), new.count("\n"))
        # liens de comparaison en bas
        t = "# C\n\n## [Unreleased]\n- a\n\n## [1.0.0] - x\n- b\n\n[Unreleased]: https://github.com/o/r/compare/v1.0.0...HEAD\n[1.0.0]: https://github.com/o/r/releases/tag/v1.0.0\n"
        new, _ = R.release_changelog(t, "1.1.0", "d", "v1.1.0", "v1.0.0")
        self.assertIn("[Unreleased]: https://github.com/o/r/compare/v1.1.0...HEAD\n[1.1.0]: https://github.com/o/r/compare/v1.0.0...v1.1.0\n[1.0.0]:", new)
        # a '## ' inside a code block does not end the section
        t = "# C\n\n## [Unreleased]\n- a\n```\n## not a heading\n```\n- b\n\n## [1.0.0] - x\n- z\n"
        _, notes = R.release_changelog(t, "1.1.0", "d", "v1.1.0", "v1.0.0")
        self.assertIn("- b", notes)
        self.assertNotIn("- z", notes)


class Integration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.origin, self.work = os.path.join(t, "origin.git"), os.path.join(t, "work")
        sh("git", "init", "--bare", "-b", "main", self.origin, cwd=t)
        sh("git", "clone", self.origin, self.work, cwd=t)
        bindir = os.path.join(t, "bin")
        os.mkdir(bindir)
        gh = os.path.join(bindir, "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, os.stat(gh).st_mode | stat.S_IEXEC)
        self.log = os.path.join(t, "gh.log")
        self.out = os.path.join(t, "out.txt")
        self.env = {"PATH": bindir + os.pathsep + os.environ["PATH"], "FAKE_GH_LOG": self.log,
                    "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "42", "GITHUB_OUTPUT": self.out,
                    "RUNNER_TEMP": t, "RELEASE_DATE": "2026-12-19",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        self.write("CHANGELOG.md", CHANGELOG.replace("## [Unreleased]\n", "## [Unreleased]\n", 1))
        self.commit("docs: initial")
        sh("git", "tag", "v1.0.0", cwd=self.work)
        sh("git", "push", "-q", "origin", "main", "--tags", cwd=self.work)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, content):
        with open(os.path.join(self.work, name), "w") as f:
            f.write(content)

    def commit(self, msg, name="f.txt"):
        os.makedirs(os.path.dirname(os.path.join(self.work, name)), exist_ok=True)
        with open(os.path.join(self.work, name), "a") as f:
            f.write(msg + "\n")
        sh("git", "add", "-A", cwd=self.work)
        sh("git", "commit", "-q", "-m", msg, cwd=self.work)

    def push(self):
        sh("git", "push", "-q", "origin", "main", cwd=self.work)

    def release(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = R.main(["--repo-dir", self.work, "--branch", "main", *args], {**self.env, **(env or {})})
        return code, out.getvalue(), err.getvalue()

    def gh_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(l) for l in f]

    def origin_log(self):
        return sh("git", "log", "--format=%s", "main", cwd=self.origin).splitlines()

    # ---------------------------------------------------------------- nominal
    def test_full_release_auto_minor(self):
        self.commit("fix: a"); self.commit("feat: b"); self.commit("docs: c"); self.push()
        code, out, err = self.release("--dispatch", "docker.yml, publish.yml",
                                      env={"FAKE_GH_CHECKRUNS": "build\tcompleted\tsuccess\thttps://x/actions/runs/7/job/1"})
        self.assertEqual(code, 0, err)
        self.assertEqual(self.origin_log()[0], "chore(release): v1.1.0")
        self.assertIn("v1.1.0", sh("git", "tag", cwd=self.origin).split())
        self.assertEqual(sh("git", "cat-file", "-t", "v1.1.0", cwd=self.origin), "tag")  # annotated
        self.assertEqual(sh("git", "rev-parse", "v1.1.0^{commit}", cwd=self.origin), sh("git", "rev-parse", "main", cwd=self.origin))
        cl = sh("git", "show", "main:CHANGELOG.md", cwd=self.origin)
        self.assertIn("## [Unreleased]\n\n## [1.1.0] - 2026-12-19\n", cl)
        calls = [c for c in self.gh_calls() if c[0] != "api"]
        self.assertEqual(calls[0][:4], ["release", "create", "v1.1.0", "--title"])
        with open(calls[0][calls[0].index("--notes-file") + 1]) as f:
            notes = f.read()
        self.assertTrue(notes.startswith("### Added"))
        self.assertEqual(calls[1], ["workflow", "run", "docker.yml", "--ref", "v1.1.0"])
        self.assertEqual(calls[2], ["workflow", "run", "publish.yml", "--ref", "v1.1.0"])
        with open(self.out) as f:
            self.assertIn("version=1.1.0\ntag=v1.1.0\n", f.read())
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), "")

    def test_dry_run_changes_nothing(self):
        self.commit("feat: b"); self.push()
        before = self.origin_log(), sh("git", "rev-parse", "HEAD", cwd=self.work)
        code, out, err = self.release("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("release v1.1.0", out)
        self.assertEqual((self.origin_log(), sh("git", "rev-parse", "HEAD", cwd=self.work)), before)
        self.assertEqual(sh("git", "tag", cwd=self.origin).split(), ["v1.0.0"])
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), "")
        self.assertFalse([c for c in self.gh_calls() if c[0] != "api"])

    def test_explicit_bump_and_version(self):
        self.commit("fix: a"); self.push()
        code, _, err = self.release("--bump", "major", "--dry-run")
        self.assertIn("v2.0.0", self.release("--bump", "major", "--dry-run")[1])
        self.assertIn("The commits suggest 'patch'", self.release("--bump", "major", "--dry-run")[1])
        self.assertIn("v3.1.4", self.release("--version", "3.1.4", "--dry-run")[1])
        self.assertIn("v3.1.4", self.release("--version", "v3.1.4", "--dry-run")[1])
        self.assertEqual(self.release("--version", "0.9.0", "--dry-run")[0], 1)
        self.assertEqual(self.release("--version", "1.0.0", "--dry-run")[0], 1)
        self.assertEqual(self.release("--version", "abc", "--dry-run")[0], 1)

    def test_auto_refuses_without_releasable_commits(self):
        self.commit("docs: a"); self.commit("Update stuff"); self.push()
        code, _, err = self.release("--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("Bump 'auto' is not possible", err)
        code, out, _ = self.release("--bump", "patch", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("without a feat:/fix:/security: prefix", out)

    def test_no_commits_since_tag(self):
        code, _, err = self.release("--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("No commit since", err)

    # ---------------------------------------------------------------- garde-fous
    def test_guards(self):
        self.commit("feat: a"); self.push()
        # arbre sale
        self.write("CHANGELOG.md", CHANGELOG + "\nx\n")
        self.assertIn("uncommitted changes", self.release("--dry-run")[2])
        sh("git", "checkout", "CHANGELOG.md", cwd=self.work)
        # mauvaise branche
        code, _, err = R.main(["--repo-dir", self.work, "--branch", "release", "--dry-run"], self.env), "", ""
        # en retard sur origin
        other = os.path.join(self.tmp.name, "other")
        sh("git", "clone", "-q", self.origin, other, cwd=self.tmp.name)
        with open(os.path.join(other, "g.txt"), "w") as f:
            f.write("x")
        sh("git", "add", "-A", cwd=other); sh("git", "commit", "-q", "-m", "fix: other", cwd=other)
        sh("git", "push", "-q", "origin", "main", cwd=other)
        code, _, err = self.release("--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("not up to date", err)

    def test_wrong_branch_and_empty_changelog(self):
        self.commit("feat: a"); self.push()
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(R.main(["--repo-dir", self.work, "--branch", "other", "--dry-run"], self.env), 1)
        self.assertIn("Started from 'main'", err.getvalue())
        self.write("CHANGELOG.md", "# C\n\n## [Unreleased]\n\n## [1.0.0] - x\n- a\n")
        sh("git", "commit", "-qam", "docs: empty", cwd=self.work); self.push()
        self.assertIn("is empty", self.release("--dry-run")[2])

    # ---------------------------------------------------------------- CI
    def test_ci_failed_blocks_and_nothing_is_pushed(self):
        self.commit("feat: a"); self.push()
        env = {"FAKE_GH_CHECKRUNS": "test\tcompleted\tfailure\thttps://x/actions/runs/7/job/1"}
        code, _, err = self.release(env=env)
        self.assertEqual(code, 1)
        self.assertIn("CI failed", err)
        self.assertEqual(sh("git", "tag", cwd=self.origin).split(), ["v1.0.0"])
        # en simulation : simple avertissement
        code, out, _ = self.release("--dry-run", env=env)
        self.assertEqual(code, 0)
        self.assertIn("would block a real release", out)
        # warn / skip passent
        self.assertEqual(self.release("--ci-check", "warn", env=env)[0], 0)

    def test_ci_pending_none_and_own_run_ignored(self):
        self.commit("feat: a"); self.push()
        self.assertIn("still running",
                      self.release(env={"FAKE_GH_CHECKRUNS": "test\tin_progress\t\thttps://x/actions/runs/7/job/1"})[2])
        # the release's own run (id 42) is ignored, even while running
        own = "release\tin_progress\t\thttps://x/actions/runs/42/job/9\nbuild\tcompleted\tsuccess\thttps://x/actions/runs/7/job/1"
        code, out, err = self.release("--dry-run", env={"FAKE_GH_CHECKRUNS": own})
        self.assertEqual(code, 0, err)
        self.assertIn("1 check(s)", out)
        # aucune CI : avertissement mais on continue
        code, out, _ = self.release("--dry-run")
        self.assertIn("No CI ran", out)
        # failing legacy status
        self.assertIn("CI failed", self.release(env={"FAKE_GH_STATUS": "1\tfailure",
                                                      "FAKE_GH_CHECKRUNS": "a\tcompleted\tsuccess\thttps://x/actions/runs/7/j"})[2])

    # ---------------------------------------------------------------- options
    def test_bump_command_files_are_in_release_commit(self):
        self.commit("feat: a"); self.push()
        code, _, err = self.release("--bump-command", 'printf "%s" "$VERSION" > VERSION && echo "tag=$TAG" > TAGFILE',
                                    "--skip-github")
        self.assertEqual(code, 0, err)
        self.assertEqual(sh("git", "show", "main:VERSION", cwd=self.origin), "1.1.0")
        self.assertEqual(sh("git", "show", "main:TAGFILE", cwd=self.origin), "tag=v1.1.0")
        self.assertFalse(self.gh_calls())

    def test_failing_bump_command_rolls_back(self):
        self.commit("feat: a"); self.push()
        head = sh("git", "rev-parse", "HEAD", cwd=self.work)
        code, _, err = self.release("--bump-command", "exit 3", "--skip-github")
        self.assertEqual(code, 1)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.work), head)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), "")
        self.assertEqual(sh("git", "tag", cwd=self.origin).split(), ["v1.0.0"])

    def test_push_rejected_rolls_back(self):
        self.commit("feat: a"); self.push()
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        head = sh("git", "rev-parse", "HEAD", cwd=self.work)
        code, _, err = self.release("--skip-github")
        self.assertEqual(code, 1)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.work), head)
        self.assertNotIn("v1.1.0", sh("git", "tag", cwd=self.work).split())
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), "")

    def test_no_create_release(self):
        self.commit("feat: a"); self.push()
        code, _, err = self.release("--no-create-release", "--dispatch", "x.yml")
        self.assertEqual(code, 0, err)
        calls = [c for c in self.gh_calls() if c[0] != "api"]
        self.assertEqual(calls, [["workflow", "run", "x.yml", "--ref", "v1.1.0"]])

    def test_release_creation_failure_is_explicit(self):
        self.commit("feat: a"); self.push()
        code, _, err = self.release(env={"FAKE_GH_FAIL_RELEASE": "1"})
        self.assertEqual(code, 1)
        self.assertIn("is pushed but the GitHub release could not be created", err)
        self.assertIn("v1.1.0", sh("git", "tag", cwd=self.origin).split())

    def test_tag_prefix_and_component_tags(self):
        for t in ("server-v1.6.4", "edge-v2.0.0", "server-v1.7.0", "1.13.0"):
            sh("git", "tag", t, cwd=self.work)
        self.commit("fix: a"); self.push()
        sh("git", "push", "-q", "origin", "--tags", cwd=self.work)
        code, out, err = self.release("--tag-prefix", "server-v", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("`server-v1.7.0` -> **`server-v1.7.1`**", out)
        code, out, _ = self.release("--dry-run")  # prefix v : ignore '1.13.0', trouve v1.0.0
        self.assertIn("`v1.0.0` -> **`v1.0.1`**", out)

    def test_paths_limit_the_commits_that_count(self):
        self.commit("feat: elsewhere", "other/f.txt")
        self.commit("fix: in the component", "comp/f.txt")
        self.push()
        code, out, err = self.release("--paths", "comp", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("-> **`v1.0.1`**", out)            # the feat outside comp/ is ignored
        self.assertIn("Commits since: 1", out)
        self.assertIn("Commits limited to: comp", out)
        code, out, _ = self.release("--paths", "other, comp", "--dry-run")
        self.assertIn("-> **`v1.1.0`**", out)            # both count: the feat makes it a minor
        code, _, err = self.release("--paths", "nothing-here", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("No commit since v1.0.0 in nothing-here", err)
        code, out, _ = self.release("--dry-run")          # no paths: every commit counts
        self.assertIn("-> **`v1.1.0`**", out)

    def test_first_release_without_tag(self):
        sh("git", "tag", "-d", "v1.0.0", cwd=self.work)
        sh("git", "push", "-q", "origin", ":refs/tags/v1.0.0", cwd=self.work)
        code, out, err = self.release("--bump", "minor", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("`none` -> **`v0.1.0`**", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
