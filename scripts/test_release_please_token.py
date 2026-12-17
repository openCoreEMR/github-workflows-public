"""Tests for the token choice in release-please-reusable.yml.

Run with `python3 -m unittest discover -s scripts`. The tests take the
"Resolve effective token" step's `run:` script out of the workflow file and
run it with bash, so they test the script the job runs, not a copy.

A caller that names an environment keeps the App key there. If the key does
not reach the job, falling back to GITHUB_TOKEN would hide the mistake: the
release PR opens as github-actions, its checks do not run, and a tag ruleset
that admits only the App refuses the tag later. So with an environment named,
the job fails unless it minted an App token. Callers that name none keep the
fallbacks they have today.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/release-please-reusable.yml"
GITHUB_TOKEN = "github-token-value"


def step(name: str) -> str:
    """The text of the step named `name`, up to the next step."""
    text = WORKFLOW.read_text()
    found = re.search(rf"^      - name: {re.escape(name)}\n(.*?)(?=^      - name: |\Z)", text, re.S | re.M)
    if not found:
        raise AssertionError(f"no step named {name!r}")
    return found.group(1)


def run_script() -> str:
    """The step's `run: |` block, dedented, with `github.token` stubbed."""
    body = step("Resolve effective token")
    block = re.search(r"^        run: \|\n((?:^          .*\n|^\s*\n)+)", body, re.M)
    if not block:
        raise AssertionError("no run block in the resolve step")
    script = "".join(line[10:] if line.strip() else "\n" for line in block.group(1).splitlines(True))
    return script.replace("${{ github.token }}", GITHUB_TOKEN)


def resolve(**env: str) -> tuple[int, str, str]:
    """Run the script with the job's credential env; return (code, token output, stdout)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "output"
        out.touch()
        base = {
            "PATH": os.environ["PATH"],
            "GITHUB_OUTPUT": str(out),
            "APP_CLIENT_ID": "",
            "HAS_APP_PRIVATE_KEY": "false",
            "PASSED_TOKEN": "",
            "APP_TOKEN": "",
            "APP_SLUG": "",
            "ENVIRONMENT_NAME": "",
            "EXPECTED_APP_SLUG": "",
        }
        done = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", run_script()],
            env={**base, **env},
            capture_output=True,
            text=True,
            check=False,
        )
        tokens = re.findall(r"^token=(.*)$", out.read_text(), re.M)
        return done.returncode, (tokens[-1] if tokens else ""), done.stdout


def job_env() -> str:
    """The release-please job's own `env:` block."""
    found = re.search(r"(?m)^    env:\n((?:^      .*\n)+)", WORKFLOW.read_text())
    if not found:
        raise AssertionError("no job-level env")
    return found.group(1)


class Pinning(unittest.TestCase):
    """The job holds the App key, so nothing it runs may move under it."""

    def test_every_action_is_pinned_to_a_full_sha(self) -> None:
        uses = re.findall(r"(?m)^\s+uses: (\S+)(.*)$", WORKFLOW.read_text())
        self.assertEqual(len(uses), 3)
        for ref, comment in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}$")
            self.assertRegex(comment, r"^ # v\d")


class KeyCustody(unittest.TestCase):
    """Only the mint step reads the private key."""

    def test_the_key_is_not_in_job_env(self) -> None:
        env = job_env()
        self.assertNotRegex(env, r"(?m)^      APP_PRIVATE_KEY:")
        self.assertIn(
            "      HAS_APP_PRIVATE_KEY: ${{ (secrets.app-private-key || secrets.RELEASE_PLEASE_PRIVATE_KEY) != '' }}\n",
            env,
        )
        self.assertIn(
            "      APP_CLIENT_ID: ${{ secrets.app-client-id || vars.RELEASE_PLEASE_CLIENT_ID }}\n", env
        )
        self.assertNotIn("PASSED_TOKEN", env)

    def test_only_the_mint_step_reads_the_key(self) -> None:
        code = "".join(line for line in WORKFLOW.read_text().splitlines(True) if not line.lstrip().startswith("#"))
        # The hoisted yes/no and the mint step's input; nothing else.
        self.assertEqual(code.count("secrets.RELEASE_PLEASE_PRIVATE_KEY"), 2)
        self.assertEqual(code.count("secrets.app-private-key"), 2)
        mint = step("Mint App token")
        self.assertIn(
            "        if: ${{ env.APP_CLIENT_ID != '' && env.HAS_APP_PRIVATE_KEY == 'true' }}\n", mint
        )
        self.assertIn(
            "          private-key: ${{ secrets.app-private-key || secrets.RELEASE_PLEASE_PRIVATE_KEY }}\n",
            mint,
        )

    def test_the_passed_token_reaches_only_the_resolve_step(self) -> None:
        self.assertEqual(WORKFLOW.read_text().count("secrets.token"), 1)
        self.assertIn("          PASSED_TOKEN: ${{ secrets.token }}\n", step("Resolve effective token"))


class EnvironmentWiring(unittest.TestCase):
    def test_the_job_runs_in_the_environment_input(self) -> None:
        text = WORKFLOW.read_text()
        self.assertRegex(text, r"(?m)^      environment:\n(?:.*\n)*?        type: string\n        default: ''$")
        self.assertRegex(text, r"(?m)^    environment: \$\{\{ inputs\.environment \}\}$")

    def test_the_resolve_step_reads_the_environment_name(self) -> None:
        resolve_step = step("Resolve effective token")
        self.assertRegex(resolve_step, r"(?m)^          ENVIRONMENT_NAME: \$\{\{ inputs\.environment \}\}$")
        self.assertRegex(resolve_step, r"(?m)^          EXPECTED_APP_SLUG: \$\{\{ inputs\.expected-app-slug \}\}$")
        self.assertRegex(resolve_step, r"(?m)^          APP_SLUG: \$\{\{ steps\.app-token\.outputs\.app-slug \}\}$")

    def test_the_inherited_key_secret_is_described_as_passed(self) -> None:
        block = re.search(r"(?ms)^      RELEASE_PLEASE_PRIVATE_KEY:\n.*?required: false$", WORKFLOW.read_text())
        self.assertIsNotNone(block)
        assert block is not None
        self.assertNotIn("should not pass it", block.group(0))
        self.assertIn("by name", block.group(0))

    def test_the_expected_app_slug_input_defaults_to_empty(self) -> None:
        self.assertRegex(
            WORKFLOW.read_text(), r"(?m)^      expected-app-slug:\n(?:.*\n)*?        type: string\n        default: ''$"
        )


class WithAnEnvironment(unittest.TestCase):
    def test_an_app_token_is_used(self) -> None:
        code, token, _ = resolve(ENVIRONMENT_NAME="release", APP_TOKEN="app-token", APP_SLUG="own", EXPECTED_APP_SLUG="own")
        self.assertEqual((code, token), (0, "app-token"))

    def test_no_key_fails_instead_of_falling_back(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release", EXPECTED_APP_SLUG="own")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn("::error", stdout)
        self.assertIn(
            "(missing: the variable RELEASE_PLEASE_CLIENT_ID and the secret RELEASE_PLEASE_PRIVATE_KEY)",
            stdout,
        )
        self.assertIn('Environment "release"', stdout)
        self.assertEqual(stdout.count("::error"), 1)
        # An environment secret the caller does not pass reaches the job empty.
        self.assertIn("the caller passes RELEASE_PLEASE_PRIVATE_KEY (by name, or with inherit)", stdout)

    def test_a_client_id_without_a_key_fails_and_names_the_key(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release", APP_CLIENT_ID="Iv1.x", EXPECTED_APP_SLUG="own")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn("(missing: the secret RELEASE_PLEASE_PRIVATE_KEY)", stdout)

    def test_a_passed_token_does_not_stand_in_for_the_app(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release", PASSED_TOKEN="passed", EXPECTED_APP_SLUG="own")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn('Environment "release" gave this job no GitHub App token', stdout)

    def test_no_secret_value_is_printed(self) -> None:
        _, _, stdout = resolve(ENVIRONMENT_NAME="release", APP_CLIENT_ID="Iv1.secretish", EXPECTED_APP_SLUG="own")
        self.assertNotIn("Iv1.secretish", stdout)


class EnvironmentNeedsExpectedApp(unittest.TestCase):
    """With an environment named and no App expected, a misspelled
    environment or a missing client id would mint the org's shared App."""

    def test_an_environment_without_an_expected_app_fails(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release", APP_TOKEN="t", APP_SLUG="shared-release")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn('Environment "release" is named, but expected-app-slug is not.', stdout)

    def test_an_expected_app_alone_is_allowed(self) -> None:
        got = resolve(APP_TOKEN="t", APP_SLUG="own-release", EXPECTED_APP_SLUG="own-release")
        self.assertEqual(got[:2], (0, "t"))


class IsolationClaim(unittest.TestCase):
    """A main-only environment keeps the key from branch workflows, not
    from workflows on the default branch, which can name it."""

    def test_the_docs_claim_no_more_than_the_environment_gives(self) -> None:
        readme = (WORKFLOW.parents[2] / "README.md").read_text()
        for text in (readme, WORKFLOW.read_text()):
            flat = " ".join(text.replace("#", " ").split())
            self.assertNotIn("out of every other workflow", flat)
            self.assertNotIn("out of reach of its repo's other workflows", flat)
            self.assertIn("as protected as the default branch", flat)


class ExpectedApp(unittest.TestCase):
    """A misspelled environment, or one without the client id, mints a token
    for the shared App; naming the App the caller expects catches both."""

    def test_the_expected_app_passes(self) -> None:
        got = resolve(
            ENVIRONMENT_NAME="release", APP_TOKEN="t", APP_SLUG="own-release", EXPECTED_APP_SLUG="own-release"
        )
        self.assertEqual(got[:2], (0, "t"))

    def test_another_app_fails_and_names_both(self) -> None:
        code, token, stdout = resolve(
            ENVIRONMENT_NAME="release", APP_TOKEN="t", APP_SLUG="shared-release", EXPECTED_APP_SLUG="own-release"
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn('the GitHub App "own-release", but minted one of "shared-release".', stdout)

    def test_no_token_fails_when_an_app_is_expected(self) -> None:
        code, token, stdout = resolve(PASSED_TOKEN="passed", EXPECTED_APP_SLUG="own-release")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn('the GitHub App "own-release", but minted none.', stdout)

    def test_the_token_is_not_written_before_the_check(self) -> None:
        code, token, _ = resolve(APP_TOKEN="t", APP_SLUG="shared-release", EXPECTED_APP_SLUG="own-release")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")


class WithoutAnEnvironment(unittest.TestCase):
    """Today's behaviour, for every caller that names no environment."""

    def test_an_app_token_is_used(self) -> None:
        self.assertEqual(resolve(APP_TOKEN="app-token")[:2], (0, "app-token"))

    def test_a_passed_token_is_next(self) -> None:
        self.assertEqual(resolve(PASSED_TOKEN="passed")[:2], (0, "passed"))

    def test_github_token_is_last(self) -> None:
        self.assertEqual(resolve()[:2], (0, GITHUB_TOKEN))


if __name__ == "__main__":
    unittest.main()
