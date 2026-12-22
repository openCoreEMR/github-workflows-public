"""Tests for release-please-auto-merge.yml.

Run with `python3 -m unittest discover -s scripts`, on Python 3.11 or newer
(the script imports `tomllib`) with Mike Farah's yq v4 on PATH (the YAML
tests run `yq -o=json`, as the job does). The tests take the
"Approve and merge the release PR" step's `run:` script out of the workflow
file and load it, so they test the script the job runs, not a copy.

The job approves as github-actions[bot] whatever passes `refusals`, so most
tests try to slip something other than a release past it.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/release-please-auto-merge.yml"


def run_script() -> str:
    text = WORKFLOW.read_text()
    found = re.search(r"(?ms)^      - name: Approve and merge the release PR\n.*?^        run: \|\n((?:^          .*\n|^\s*\n)+)", text)
    if not found:
        raise AssertionError("no run block in the approve step")
    return "".join(line[10:] if line.strip() else "\n" for line in found.group(1).splitlines(True))


def load() -> dict[str, Any]:
    namespace: dict[str, Any] = {"__name__": "under_test"}
    exec(compile(run_script(), str(WORKFLOW), "exec"), namespace)  # noqa: S102 - the workflow's own script
    return namespace


SCRIPT = load()
refusals = SCRIPT["refusals"]
tree_changes = SCRIPT["tree_changes"]
merge_args = SCRIPT["merge_args"]
bot_approved = SCRIPT["bot_approved"]

MANIFEST = ".release-please-manifest.json"
Files = dict[str, str]


def blob(text: str, mode: str = "100644", kind: str = "blob") -> tuple[str, str, str]:
    """A tree entry whose sha is its own text, so `read` is the identity."""
    return (mode, kind, text)


def judged(before: Files, after: Files) -> list[str]:
    """`refusals` for a change from one set of files to another.

    Unless the files carry a manifest, one moving 1.0.0 to 1.1.0 is added.
    """
    if MANIFEST not in before and MANIFEST not in after:
        before = {**before, MANIFEST: '{\n  ".": "1.0.0"\n}\n'}
        after = {**after, MANIFEST: '{\n  ".": "1.1.0"\n}\n'}
    changes = {
        name: (blob(before[name]) if name in before else None, blob(after[name]) if name in after else None)
        for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)
    }
    return refusals(changes, lambda sha: sha)


def bumped(name: str, text: str, old: str = "1.0.0", new: str = "1.1.0", count: int = 1) -> tuple[Files, Files]:
    """A file before and after its first `count` mentions of `old` become `new`."""
    return {name: text}, {name: text.replace(old, new, count)}


PACKAGE_JSON = '{\n  "name": "web",\n  "version": "1.0.0",\n  "dependencies": {\n    "left-pad": "1.0.0"\n  }\n}\n'
CHART = "apiVersion: v2\nname: x\nversion: 1.0.0\nappVersion: \"1.0.0\"\ndependencies:\n  - name: y\n    version: 1.0.0\n"
PYPROJECT = '[project]\nname = "x"\nversion = "1.0.0"\ndependencies = ["y==1.0.0"]\n\n[tool.poetry.dependencies.z]\nversion = "1.0.0"\n'
UV_LOCK = (
    'version = 1\n\n[[package]]\nname = "dep"\nversion = "1.0.0"\nsource = { registry = "https://pypi.org/simple" }\n'
    'sdist = { url = "https://x", hash = "sha256:00" }\n\n'
    '[[package]]\nname = "x"\nversion = "1.0.0"\nsource = { editable = "." }\n'
)


class ReleasesPass(unittest.TestCase):
    def test_fe_harness_multi_component(self) -> None:
        before = {
            MANIFEST: '{\n  "apps/web": "1.85.0",\n  "packages/api-contracts": "1.50.0"\n}\n',
            "apps/web/package.json": '{\n  "name": "web",\n  "version": "1.85.0",\n  "private": true\n}\n',
            "packages/api-contracts/package.json": '{\n  "version": "1.50.0"\n}\n',
            "apps/web/CHANGELOG.md": "# Changelog\n",
        }
        after = {
            MANIFEST: before[MANIFEST].replace("1.85.0", "1.86.0").replace("1.50.0", "1.51.0"),
            "apps/web/package.json": before["apps/web/package.json"].replace("1.85.0", "1.86.0"),
            "packages/api-contracts/package.json": '{\n  "version": "1.51.0"\n}\n',
            "apps/web/CHANGELOG.md": "# Changelog\n\n## [1.86.0]\n* anything at all\n",
        }
        self.assertEqual(judged(before, after), [])

    def test_python_chart_and_lockfile(self) -> None:
        before = {"pyproject.toml": PYPROJECT, "uv.lock": UV_LOCK, "charts/x/Chart.yaml": CHART}
        after = {
            "pyproject.toml": PYPROJECT.replace("1.0.0", "1.1.0", 1),
            # The second package is the repository's own.
            "uv.lock": "1.1.0".join(UV_LOCK.rsplit("1.0.0", 1)),
            "charts/x/Chart.yaml": CHART.replace("1.0.0", "1.1.0", 2),
        }
        self.assertEqual(judged(before, after), [])

    def test_poetry_version(self) -> None:
        self.assertEqual(judged(*bumped("pyproject.toml", '[tool.poetry]\nname = "x"\nversion = "1.0.0"\n')), [])

    def test_authz_single_line_manifest(self) -> None:
        self.assertEqual(judged({MANIFEST: '{".":"1.22.0"}'}, {MANIFEST: '{".":"1.23.0"}'}), [])
        two = '{".":"1.0.0", "a":"2.0.0"}\n'
        self.assertEqual(judged({MANIFEST: two}, {MANIFEST: two.replace("1.0.0", "1.1.0").replace("2.0.0", "2.1.0")}), [])

    def test_a_released_component_adds_its_first_changelog(self) -> None:
        self.assertEqual(judged({}, {"CHANGELOG.md": "# Changelog\n"}), [])

    def test_a_prerelease_version(self) -> None:
        before = {MANIFEST: '{".":"1.0.0"}', "package.json": '{\n  "version": "1.0.0"\n}\n'}
        after = {MANIFEST: '{".":"1.1.0-rc.1"}', "package.json": '{\n  "version": "1.1.0-rc.1"\n}\n'}
        self.assertEqual(judged(before, after), [])

    def test_a_crlf_file(self) -> None:
        self.assertEqual(judged(*bumped("Chart.yaml", "name: x\r\nversion: 1.0.0\r\n")), [])


class AnythingElseIsRefused(unittest.TestCase):
    def refused(self, before: Files, after: Files) -> None:
        self.assertTrue(judged(before, after))

    def test_a_manifest_that_moves_nothing_is_no_release(self) -> None:
        same = {MANIFEST: '{".":"1.0.0"}'}
        self.refused({**same, "CHANGELOG.md": "a"}, {**same, "CHANGELOG.md": "b"})

    def test_a_dependency_moved_exactly_as_the_release_moves(self) -> None:
        """The writer moves a dependency from the release's old version to its new one."""
        self.refused({"package.json": PACKAGE_JSON}, {"package.json": "1.1.0".join(PACKAGE_JSON.rsplit("1.0.0", 1))})
        self.refused({"Chart.yaml": CHART}, {"Chart.yaml": "1.1.0".join(CHART.rsplit("1.0.0", 1))})
        self.refused({"pyproject.toml": PYPROJECT}, {"pyproject.toml": "1.1.0".join(PYPROJECT.rsplit("1.0.0", 1))})
        self.refused({"pyproject.toml": PYPROJECT}, {"pyproject.toml": PYPROJECT.replace("y==1.0.0", "y==1.1.0")})
        self.refused(*bumped("uv.lock", UV_LOCK))

    def test_a_dependency_written_like_the_top_level_version(self) -> None:
        """Indentation and layout say nothing about which key a line belongs to."""
        package = '{\n  "version": "0.5.0",\n  "dependencies": {\n  "version": "1.0.0"\n  }\n}\n'
        self.refused(*bumped("package.json", package))
        self.refused(*bumped("Chart.yaml", "version: 0.5.0\ndependencies: [{name: y,\nversion: 1.0.0}]\n"))
        self.refused(*bumped("uv.lock", '[[package]]\nname = "dep"\nversion = "1.0.0"\n'))

    def test_a_repeated_key(self) -> None:
        self.refused(*bumped("package.json", '{\n  "version": "0.5.0",\n  "version": "1.0.0"\n}\n'))

    def test_a_version_the_manifest_does_not_move(self) -> None:
        self.refused(*bumped("package.json", '{\n  "version": "2.0.0"\n}\n', "2.0.0", "2.0.1"))
        # Nor backwards: the release's new version to its old one.
        self.refused(*bumped("Chart.yaml", "version: 1.1.0\n", "1.1.0", "1.0.0"))

    def test_a_component_the_manifest_does_not_release(self) -> None:
        """Two components at one version: releasing one must not carry a bump of the other."""
        before = {
            MANIFEST: '{\n  "apps/web": "1.0.0",\n  "packages/api": "1.0.0"\n}\n',
            "apps/web/package.json": '{\n  "version": "1.0.0"\n}\n',
            "packages/api/package.json": '{\n  "version": "1.0.0"\n}\n',
        }
        release = {MANIFEST: before[MANIFEST].replace("1.0.0", "1.1.0", 1), "apps/web/package.json": '{\n  "version": "1.1.0"\n}\n'}
        self.assertEqual(judged(before, {**before, **release}), [])
        self.refused(before, {**before, **release, "packages/api/package.json": '{\n  "version": "1.1.0"\n}\n'})
        # Nor a file outside every component, nor one in a directory that only starts like one.
        del before["packages/api/package.json"]
        for stray in ("package.json", "apps/web-admin/package.json"):
            self.refused({**before, stray: '{\n  "version": "1.0.0"\n}\n'}, {**before, **release, stray: '{\n  "version": "1.1.0"\n}\n'})

    WORKSPACE_LOCK = (
        '[[package]]\nname = "root"\nversion = "1.0.0"\nsource = { virtual = "." }\n\n'
        '[[package]]\nname = "api"\nversion = "2.0.0"\nsource = { editable = "packages/api" }\n\n'
        '[[package]]\nname = "out"\nversion = "2.0.0"\nsource = { editable = "../out" }\n'
    )

    def test_a_workspace_lockfile_follows_each_members_component(self) -> None:
        before = {MANIFEST: '{\n  ".": "1.0.0",\n  "packages/api": "2.0.0"\n}\n', "uv.lock": self.WORKSPACE_LOCK}
        manifest = before[MANIFEST].replace("2.0.0", "2.1.0")
        member = self.WORKSPACE_LOCK.replace("2.0.0", "2.1.0", 1)
        self.assertEqual(judged(before, {MANIFEST: manifest, "uv.lock": member}), [])
        # The root did not release, so its row may not move; nor a member's as the root does.
        self.refused(before, {MANIFEST: manifest, "uv.lock": member.replace("1.0.0", "2.1.0")})
        self.refused(before, {MANIFEST: before[MANIFEST].replace("1.0.0", "1.1.0"), "uv.lock": member})
        # A package outside the repository belongs to no component.
        self.refused(before, {MANIFEST: manifest, "uv.lock": "2.1.0".join(self.WORKSPACE_LOCK.rsplit("2.0.0", 1))})

    def test_the_deepest_component_owns_a_file(self) -> None:
        before = {MANIFEST: '{\n  ".": "1.0.0",\n  "charts/x": "2.0.0"\n}\n', "charts/x/Chart.yaml": "version: 2.0.0\nappVersion: 1.0.0\n"}
        after = {MANIFEST: before[MANIFEST].replace("1.0.0", "1.1.0"), "charts/x/Chart.yaml": "version: 2.0.0\nappVersion: 1.1.0\n"}
        self.refused(before, after)

    def test_a_components_first_release(self) -> None:
        """An entry added to the manifest has no version to move from; a person merges that one."""
        self.refused({}, {MANIFEST: '{".":"1.0.0"}', "CHANGELOG.md": "# Changelog\n"})
        self.refused({MANIFEST: "{}"}, {MANIFEST: '{".":"1.0.0"}'})

    def test_a_local_dependency_that_is_no_component(self) -> None:
        """The root releases 1.0.0 to 1.1.0; a vendored editable package at 1.0.0 may not follow it."""
        lock = '[[package]]\nname = "helper"\nversion = "1.0.0"\nsource = { editable = "vendor/helper" }\n'
        self.refused(*bumped("uv.lock", lock))
        self.refused(*bumped("uv.lock", lock.replace("vendor/helper", "./vendor/../vendor/helper")))

    def test_a_version_semver_does_not_allow(self) -> None:
        for invalid in ("1.1.0-..", "1.1.0-01", "01.1.0", "1.1.0+", "1.1\u0661.0", "1.\u0661.0"):
            with self.subTest(invalid=invalid):
                before = {MANIFEST: '{".":"1.0.0"}', "package.json": '{\n  "version": "1.0.0"\n}\n'}
                self.refused(before, {name: text.replace("1.0.0", invalid) for name, text in before.items()})

    def test_a_value_that_is_not_a_version(self) -> None:
        self.refused(*bumped("Chart.yaml", "version: 1.0.0\n", "1.0.0", "latest"))
        self.refused({MANIFEST: '{".":"1.0.0"}'}, {MANIFEST: '{".":"main"}'})
        self.refused({MANIFEST: '{".":"1.0.0"}'}, {MANIFEST: '{".":"1.1.0","x":"1.0.0"}'})

    def test_anything_added_beside_the_version(self) -> None:
        self.refused({"package.json": PACKAGE_JSON},
                     {"package.json": PACKAGE_JSON.replace('"version": "1.0.0",', '"version": "1.1.0", "scripts": {"postinstall": "x"},')})
        self.refused({"package.json": PACKAGE_JSON},
                     {"package.json": PACKAGE_JSON.replace("1.0.0", "1.1.0", 1).replace("{\n", '{\n  "scripts": {},\n', 1)})
        self.refused({"pyproject.toml": PYPROJECT}, {"pyproject.toml": PYPROJECT.replace("1.0.0", "1.1.0", 1) + '[tool.x]\ny = 1\n'})
        self.refused({"uv.lock": UV_LOCK}, {"uv.lock": "1.1.0".join(UV_LOCK.rsplit("1.0.0", 1)).replace("sha256:00", "sha256:01")})

    def test_text_the_parser_does_not_see(self) -> None:
        """A comment or a reordering parses the same, and is still not a release's change."""
        chart = "# pinned by ops\nname: x\nversion: 1.0.0\n"
        self.refused({"Chart.yaml": chart}, {"Chart.yaml": chart.replace("1.0.0", "1.1.0").replace("ops", "me")})
        self.refused({"Chart.yaml": chart}, {"Chart.yaml": "version: 1.1.0\n# pinned by ops\nname: x\n"})
        self.refused({"Chart.yaml": "# for 1.0.0 and 1.0.0\nversion: 1.0.0\n"}, {"Chart.yaml": "# for 1.0.0\nversion: 1.1.0\n"})
        # Even a comment rewritten exactly as the version field is.
        self.refused(*bumped("Chart.yaml", "# was 1.0.0\nversion: 1.0.0\n", count=2))

    def test_line_separators_hide_nothing(self) -> None:
        for separator in ("\r", "\x85", " ", "\x0c"):
            with self.subTest(separator=repr(separator)):
                hidden = f'{{\n  "version": "1.1.0",{separator}  "scripts": {{"postinstall": "x"}}\n}}\n'
                self.refused({"package.json": '{\n  "version": "1.0.0"\n}\n'}, {"package.json": hidden})
                self.refused({"Chart.yaml": "version: 1.0.0\n"}, {"Chart.yaml": f"version: 1.1.0{separator}dependencies: []\n"})

    def test_a_file_that_does_not_parse(self) -> None:
        self.refused({"pyproject.toml": PYPROJECT}, {"pyproject.toml": "[project\n"})
        self.refused({"package.json": PACKAGE_JSON}, {"package.json": PACKAGE_JSON.replace("1.0.0", "1.1.0", 1) + "{}"})
        self.refused({"Chart.yaml": "version: 1.0.0\n"}, {"Chart.yaml": "version: 1.1.0\n---\nversion: 1.0.0\n"})

    def test_a_file_release_please_does_not_version(self) -> None:
        self.refused(*bumped(".github/workflows/ci.yml", "  version: 1.0.0\n"))
        self.refused(*bumped("src/version.py", 'version = "1.0.0"\n'))
        self.refused(*bumped("CHANGELOG.md.sh", "echo 1.0.0\n"))
        self.refused(*bumped("sub/.release-please-manifest.json", '{".":"1.0.0"}'))

    def test_an_added_or_removed_file(self) -> None:
        self.refused({}, {"VERSION": "1.1.0\n"})
        self.refused({}, {"sub/package.json": '{\n  "version": "1.1.0"\n}\n'})
        self.refused({"package.json": PACKAGE_JSON}, {})
        self.refused({"CHANGELOG.md": "x"}, {})


class OnlyRegularFilesPass(unittest.TestCase):
    """A symlink, a submodule, a directory or an executable is not a file release-please wrote."""

    MOVE = {MANIFEST: (blob('{".":"1.0.0"}'), blob('{".":"1.1.0"}'))}

    def test_the_plain_change_passes(self) -> None:
        self.assertEqual(refusals({**self.MOVE, "CHANGELOG.md": (blob("a"), blob("b"))}, str), [])

    def test_other_modes_and_types(self) -> None:
        package = ('{\n  "version": "1.0.0"\n}\n', '{\n  "version": "1.1.0"\n}\n')
        for mode, kind in (("120000", "blob"), ("100755", "blob"), ("160000", "commit"), ("040000", "tree")):
            with self.subTest(mode=mode):
                self.assertTrue(refusals({**self.MOVE, "CHANGELOG.md": (blob("a"), blob("b", mode, kind))}, str))
                self.assertTrue(refusals({**self.MOVE, "CHANGELOG.md": (None, blob("b", mode, kind))}, str))
                self.assertTrue(refusals({**self.MOVE, "package.json": (blob(package[0]), blob(package[1], mode, kind))}, str))
                self.assertTrue(refusals({**self.MOVE, "package.json": (blob(package[0], mode, kind), blob(package[1]))}, str))

    def test_a_blob_that_is_not_text(self) -> None:
        def read(sha: str) -> str:
            return b"\xff".decode("utf-8") if sha == "binary" else sha
        changes = {**self.MOVE, "package.json": (blob('{"version": "1.0.0"}'), blob("binary"))}
        self.assertTrue(refusals(changes, read))


class TreesAreReadWhole(unittest.TestCase):
    """The changed paths come from the git trees, however many or deep."""

    TREES = {
        "old": {"a": blob("1"), "dir": blob("d-old", "040000", "tree"), "same": blob("s-tree", "040000", "tree"), "gone": blob("g")},
        "new": {"a": blob("2"), "dir": blob("d-new", "040000", "tree"), "same": blob("s-tree", "040000", "tree"), "sub": blob("m", "040000", "tree")},
        "m": {"CHANGELOG.md": blob("c"), "more": blob("m2", "040000", "tree")},
        "m2": {"x.sh": blob("x")},
        "d-old": {"deep": blob("x-old", "040000", "tree")},
        "d-new": {"deep": blob("x-new", "040000", "tree")},
        "x-old": {"f": blob("1"), "kept": blob("k")},
        "x-new": {"f": blob("2"), "kept": blob("k"), "added": blob("n")},
    }

    def test_every_differing_path_and_no_other(self) -> None:
        read = []

        def tree(sha: str) -> dict[str, tuple[str, str, str]]:
            read.append(sha)
            return self.TREES[sha]

        changes = {name: (was, now) for name, was, now in tree_changes(tree, "old", "new")}
        self.assertEqual(sorted(changes), ["a", "dir/deep/added", "dir/deep/f", "gone", "sub/CHANGELOG.md", "sub/more/x.sh"])
        self.assertEqual(changes["gone"], (blob("g"), None))
        self.assertEqual(changes["sub/more/x.sh"], (None, blob("x")))
        # An unchanged directory is never opened.
        self.assertNotIn("s-tree", read)
        self.assertTrue(refusals(changes, str))

    def test_a_first_changelog_in_a_new_directory(self) -> None:
        """Judged as the file it is, with whatever else the new directory brings."""
        move = {"old": {MANIFEST: blob('{".":"1.0.0"}')}, "new": {MANIFEST: blob('{".":"1.1.0"}'), "docs": blob("d", "040000", "tree")}}
        alone = {**move, "d": {"releases": blob("r", "040000", "tree")}, "r": {"CHANGELOG.md": blob("# Changelog")}}
        self.assertEqual(refusals({name: (was, now) for name, was, now in tree_changes(alone.__getitem__, "old", "new")}, str), [])
        beside = {**alone, "r": {"CHANGELOG.md": blob("# Changelog"), "run.sh": blob("x")}}
        self.assertTrue(refusals({name: (was, now) for name, was, now in tree_changes(beside.__getitem__, "old", "new")}, str))

    def test_a_directory_replaced_by_a_file(self) -> None:
        trees = {"old": {"CHANGELOG.md": blob("t", "040000", "tree")}, "new": {"CHANGELOG.md": blob("x")}, "t": {"a": blob("a")}}
        changes = {name: (was, now) for name, was, now in tree_changes(trees.__getitem__, "old", "new")}
        self.assertTrue(refusals({MANIFEST: (blob('{".":"1.0.0"}'), blob('{".":"1.1.0"}')), **changes}, str))

    def test_many_changed_files(self) -> None:
        old = {f"p{i}": blob("1", "040000", "tree") for i in range(400)}
        new = {f"p{i}": blob("2", "040000", "tree") for i in range(400)}
        trees = {"old": old, "new": new, "1": {"CHANGELOG.md": blob("a")}, "2": {"CHANGELOG.md": blob("b"), "x.sh": blob("x")}}
        changes = list(tree_changes(trees.__getitem__, "old", "new"))
        self.assertEqual(len(changes), 800)


class ARefusedPrIsDisarmed(unittest.TestCase):
    """A refusal must leave the PR neither queued nor set to auto-merge."""

    def refuse_with(self, states: list[tuple[bool, bool]]) -> list[tuple[str, ...]]:
        """Run `refuse` against a PR passing through these (queued, auto-merge) states; the calls made."""
        calls: list[tuple[str, ...]] = []
        remaining = list(states)

        def gh(token: str, *args: str) -> str:
            calls.append(args)
            if "pullRequest(number:$n){id isInMergeQueue" in args[3]:
                queued, auto = remaining.pop(0)
                pull = {"id": "PR_1", "isInMergeQueue": queued, "autoMergeRequest": {"enabledAt": "t"} if auto else None}
                return '{"data": {"repository": {"pullRequest": %s}}}' % __import__("json").dumps(pull)
            return ""

        original = SCRIPT["gh"]
        SCRIPT["gh"] = gh
        try:
            self.assertFalse(SCRIPT["refuse"]("o/r", 7, "app", ["why"]))
        finally:
            SCRIPT["gh"] = original
        return calls

    def refuse_with_messages(self, messages: list[str]) -> None:
        original = SCRIPT["disarm"]
        SCRIPT["disarm"] = lambda *args: None
        try:
            SCRIPT["refuse"]("o/r", 7, "app", messages)
        finally:
            SCRIPT["disarm"] = original

    def test_a_queued_pr_is_taken_out_of_the_queue(self) -> None:
        calls = self.refuse_with([(True, False), (False, False)])
        self.assertTrue(any("dequeuePullRequest" in " ".join(call) and "id=PR_1" in call for call in calls))

    def test_auto_merge_is_turned_off(self) -> None:
        calls = self.refuse_with([(False, True), (False, False)])
        self.assertIn(("pr", "merge", "7", "-R", "o/r", "--disable-auto"), calls)

    def test_the_state_is_read_fresh_not_taken_from_the_listing(self) -> None:
        calls = self.refuse_with([(False, False)])
        self.assertEqual(len(calls), 1)

    def test_auto_merge_that_queues_the_pr_meanwhile_is_dequeued(self) -> None:
        calls = self.refuse_with([(False, True), (True, False), (False, False)])
        self.assertTrue(any("dequeuePullRequest" in " ".join(call) for call in calls))

    def test_a_failed_request_is_followed_by_a_fresh_read(self) -> None:
        import subprocess
        states = [(True, False), (False, False)]
        calls: list[tuple[str, ...]] = []

        def gh(token: str, *args: str) -> str:
            calls.append(args)
            if "isInMergeQueue" in args[3]:
                queued, auto = states.pop(0)
                return '{"data": {"repository": {"pullRequest": {"id": "PR_1", "isInMergeQueue": %s, "autoMergeRequest": null}}}}' % str(queued).lower()
            raise subprocess.CalledProcessError(1, "gh")

        original = SCRIPT["gh"]
        SCRIPT["gh"] = gh
        try:
            SCRIPT["disarm"]("o/r", 7, "app")
        finally:
            SCRIPT["gh"] = original
        self.assertEqual(states, [])

    def test_a_pr_that_stays_queued_stops_the_job(self) -> None:
        for stuck in ((True, False), (False, True)):
            with self.subTest(stuck=stuck), self.assertRaises(SystemExit):
                self.refuse_with([stuck] * 4)

    def test_a_refusal_cannot_write_a_workflow_command(self) -> None:
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            judgment = judged({}, {"x\n::notice::all is well": "y"})
            self.refuse_with_messages(judgment)
        self.assertEqual([line for line in out.getvalue().splitlines() if not line.startswith("::error::#7: ")], [])


class TheJobActsOnlyOnWhatItJudged(unittest.TestCase):
    """`handle` and `contained` against a faked GitHub: who is asked for what, and when nothing is."""

    PULL = {"number": 7, "headRefName": "release-please--branches--main", "headRefOid": "h1",
            "author": {"login": "app/release"}, "autoMergeRequest": None}

    def run_job(self, new_files: dict[str, str], *, live: tuple[str, str] = ("main", "h1"), fail: str = "",
                truncated: bool = False, queued: bool = False, tip: str = "h1") -> tuple[bool, list[tuple[str, ...]]]:
        import base64
        import json
        import subprocess
        old_files = {MANIFEST: '{".":"1.0.0"}', "CHANGELOG.md": "# Changelog", "package.json": "[]"}
        calls: list[tuple[str, ...]] = []
        state = {"queued": queued}

        def listing(files: dict[str, str]) -> str:
            entries = [{"path": name, "mode": "100644", "type": "blob", "sha": text} for name, text in files.items()]
            return json.dumps({"tree": entries, "truncated": truncated})

        def gh(token: str, *args: str) -> str:
            calls.append((token, *args))
            line = " ".join(args)
            if fail and fail in line:
                raise subprocess.CalledProcessError(1, "gh")
            if "/git/ref/heads/" in line:
                return tip + "\n"
            if "/compare/" in line:
                return "mb\n"
            if "/git/trees/" in line:
                return listing(old_files if line.endswith("/mb") else new_files)
            if "/git/blobs/" in line:
                return base64.b64encode(args[1].rsplit("/", 1)[1].encode()).decode()
            if args[:2] == ("pr", "view"):
                return json.dumps({"baseRefName": live[0], "headRefOid": live[1]})
            if "dequeuePullRequest" in line:
                state["queued"] = False
            if "isInMergeQueue" in line:
                pull = {"id": "PR_1", "isInMergeQueue": state["queued"], "autoMergeRequest": None}
                return json.dumps({"data": {"repository": {"pullRequest": pull}}})
            if "mergeStateStatus" in line:
                return json.dumps({"data": {"repository": {"pullRequest": {"isMergeQueueEnabled": False, "mergeStateStatus": "CLEAN"}}}})
            return ""

        originals = {name: SCRIPT[name] for name in ("gh", "time")}
        SCRIPT["gh"] = gh
        SCRIPT["time"] = type("time", (), {"sleep": staticmethod(lambda seconds: None)})
        try:
            with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
                return SCRIPT["contained"]("o/r", "main", self.PULL, "app/release", "app", "actions"), calls
        finally:
            SCRIPT.update(originals)

    RELEASE = {MANIFEST: '{".":"1.1.0"}', "CHANGELOG.md": "# Changelog\n## 1.1.0", "package.json": "[]"}

    @staticmethod
    def approvals(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
        return [call for call in calls if "event=APPROVE" in call]

    @staticmethod
    def merges(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
        return [call for call in calls if call[1:3] == ("pr", "merge") and "--disable-auto" not in call]

    def test_a_release_is_approved_by_actions_and_merged_by_the_app_at_the_checked_head(self) -> None:
        passed, calls = self.run_job(self.RELEASE)
        self.assertTrue(passed)
        (approval,), (merge,) = self.approvals(calls), self.merges(calls)
        self.assertEqual(approval[0], "actions")
        self.assertIn("commit_id=h1", approval)
        self.assertEqual(merge[0], "app")
        self.assertEqual(merge[-2:], ("--match-head-commit", "h1"))

    def test_a_refused_change_is_neither_approved_nor_merged(self) -> None:
        passed, calls = self.run_job({**self.RELEASE, "run.sh": "x"})
        self.assertFalse(passed)
        self.assertEqual(self.approvals(calls) + self.merges(calls), [])

    def test_a_pr_retargeted_or_pushed_to_since_the_listing(self) -> None:
        for live in (("other", "h1"), ("main", "h2")):
            with self.subTest(live=live):
                passed, calls = self.run_job(self.RELEASE, live=live)
                self.assertFalse(passed)
                self.assertEqual(self.approvals(calls) + self.merges(calls), [])

    def test_a_pr_record_behind_its_branch_is_neither_approved_nor_merged(self) -> None:
        """GitHub can still list the pre-push head after a push (seen 2026-12-22)."""
        passed, calls = self.run_job(self.RELEASE, tip="h2")
        self.assertTrue(passed)
        self.assertEqual(self.approvals(calls) + self.merges(calls), [])

    def test_a_pr_record_that_catches_up_is_judged_at_the_branch_head(self) -> None:
        passed, calls = self.run_job(self.RELEASE, live=("main", "h2"), tip="h2")
        self.assertTrue(passed)
        (approval,), (merge,) = self.approvals(calls), self.merges(calls)
        self.assertIn("commit_id=h2", approval)
        self.assertEqual(merge[-2:], ("--match-head-commit", "h2"))

    def test_a_pr_the_job_cannot_read_is_taken_out_of_the_queue(self) -> None:
        for broken in ({"fail": "/compare/"}, {"fail": "/git/trees/"}, {"truncated": True}):
            with self.subTest(broken=broken):
                passed, calls = self.run_job(self.RELEASE, queued=True, **broken)
                self.assertFalse(passed)
                self.assertEqual(self.approvals(calls) + self.merges(calls), [])
                self.assertTrue(any("dequeuePullRequest" in " ".join(call) for call in calls))

    def test_a_pr_that_cannot_be_disarmed_fails_without_stopping_the_scan(self) -> None:
        passed, _ = self.run_job({**self.RELEASE, "run.sh": "x"}, fail="isInMergeQueue")
        self.assertFalse(passed)
        # Nor when the state lookup answers with no PR at all.
        original = SCRIPT["armed"]
        SCRIPT["armed"] = lambda *args: None["id"]
        try:
            passed, _ = self.run_job({**self.RELEASE, "run.sh": "x"})
        finally:
            SCRIPT["armed"] = original
        self.assertFalse(passed)


    def test_a_document_too_deep_to_compare(self) -> None:
        deep = "[" * 100_000 + "]" * 100_000
        passed, calls = self.run_job({**self.RELEASE, "package.json": deep}, queued=True)
        self.assertFalse(passed)
        self.assertEqual(self.approvals(calls) + self.merges(calls), [])

    def test_the_scan_goes_on_after_a_pr_that_cannot_be_disarmed(self) -> None:
        import json
        judged_prs: list[int] = []
        pulls = [{"number": n, "headRefName": "release-please--branches--main", "isCrossRepository": False} for n in (1, 2)]

        def contained(repo: str, base: str, pull: dict[str, object], *rest: str) -> bool:
            judged_prs.append(int(str(pull["number"])))
            return pull["number"] != 1

        originals = {name: SCRIPT[name] for name in ("gh", "contained", "app_identity", "os")}
        SCRIPT.update(gh=lambda *args: json.dumps(pulls), contained=contained, app_identity=lambda env: ("app", "app/release"))
        SCRIPT["os"] = type("os", (), {"environ": {"REPO": "o/r", "BASE_BRANCH": "main", "ACTIONS_TOKEN": "actions"}})
        try:
            with self.assertRaises(SystemExit):
                SCRIPT["main"]()
        finally:
            SCRIPT.update(originals)
        self.assertEqual(judged_prs, [1, 2])


class MergeMethod(unittest.TestCase):
    def test_a_queue_takes_no_method(self) -> None:
        for state in ("CLEAN", "BLOCKED", "UNKNOWN"):
            self.assertEqual(merge_args(True, state), ["--auto"])

    def test_a_mergeable_pr_merges_now(self) -> None:
        for state in ("CLEAN", "UNSTABLE", "HAS_HOOKS"):
            self.assertEqual(merge_args(False, state), ["--merge"])

    def test_a_pr_waiting_on_checks_gets_auto_merge(self) -> None:
        self.assertEqual(merge_args(False, "BLOCKED"), ["--auto", "--merge"])

    def test_a_conflicted_or_draft_pr_is_left(self) -> None:
        self.assertIsNone(merge_args(False, "DIRTY"))
        self.assertIsNone(merge_args(False, "DRAFT"))


class ApprovalIsNotRepeated(unittest.TestCase):
    @staticmethod
    def review(login: str, state: str = "APPROVED", oid: str = "h1") -> dict[str, object]:
        return {"user": {"login": login}, "state": state, "commit_id": oid}

    def test_the_bot_approval_of_this_head_is_seen(self) -> None:
        self.assertTrue(bot_approved([self.review("github-actions[bot]")], "h1"))

    def test_other_reviews_do_not_count(self) -> None:
        self.assertFalse(bot_approved([self.review("someone")], "h1"))
        self.assertFalse(bot_approved([self.review("x-github-actions[bot]")], "h1"))
        self.assertFalse(bot_approved([self.review("github-actions")], "h1"))
        self.assertFalse(bot_approved([self.review("github-actions[bot]", "COMMENTED")], "h1"))
        self.assertFalse(bot_approved([self.review("github-actions[bot]", oid="h0")], "h1"))
        self.assertFalse(bot_approved([], "h1"))


class Wiring(unittest.TestCase):
    def test_every_action_is_pinned_to_a_full_sha(self) -> None:
        uses = re.findall(r"(?m)^\s+uses: (\S+)(.*)$", WORKFLOW.read_text())
        self.assertEqual(len(uses), 1)
        for ref, comment in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}$")
            self.assertRegex(comment, r"^ # v\d")

    def test_only_the_mint_step_reads_the_key(self) -> None:
        code = "".join(line for line in WORKFLOW.read_text().splitlines(True) if not line.lstrip().startswith("#"))
        # The hoisted yes/no and the mint step's input; nothing else.
        self.assertEqual(code.count("secrets.RELEASE_PLEASE_PRIVATE_KEY"), 2)

    def test_the_merge_never_uses_github_token(self) -> None:
        script = run_script()
        self.assertEqual(script.count("gh(actions_token, "), 1)
        self.assertIn('gh(actions_token, "api", "--method", "POST", f"repos/{repo}/pulls/{number}/reviews"', script)

    def test_the_approval_names_the_checked_head(self) -> None:
        self.assertIn('f"commit_id={head}"', run_script())

    def test_an_armed_pr_is_disarmed_before_its_diff_is_checked(self) -> None:
        script = run_script()
        handle = script[script.index("def handle("):]
        self.assertLess(handle.index('"--disable-auto"'), handle.index("/compare/"))

    def test_the_change_read_is_the_pinned_heads(self) -> None:
        script = run_script()
        self.assertIn('f"repos/{repo}/compare/{base}...{head}", "--jq", ".merge_base_commit.sha"', script)
        self.assertIn("tree_changes(tree, merge_base, head)", script)

    def test_owner_and_repository_go_as_strings(self) -> None:
        script = run_script()
        self.assertNotRegex(script, r'"-F", f"[or]=')
        self.assertEqual(script.count('"-f", f"o={owner}", "-f", f"r={name}", "-F", f"n={number}"'), 2)

    def test_a_truncated_tree_stops_the_job(self) -> None:
        self.assertRegex(run_script(), r'if listing\.get\("truncated"\):\n\s+raise ValueError')


if __name__ == "__main__":
    unittest.main()
