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
            "APP_PRIVATE_KEY": "",
            "PASSED_TOKEN": "",
            "APP_TOKEN": "",
            "ENVIRONMENT_NAME": "",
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


class EnvironmentWiring(unittest.TestCase):
    def test_the_job_runs_in_the_environment_input(self) -> None:
        text = WORKFLOW.read_text()
        self.assertRegex(text, r"(?m)^      environment:\n(?:.*\n)*?        type: string\n        default: ''$")
        self.assertRegex(text, r"(?m)^    environment: \$\{\{ inputs\.environment \}\}$")

    def test_the_resolve_step_reads_the_environment_name(self) -> None:
        self.assertRegex(
            step("Resolve effective token"),
            r"(?m)^          ENVIRONMENT_NAME: \$\{\{ inputs\.environment \}\}$",
        )


class WithAnEnvironment(unittest.TestCase):
    def test_an_app_token_is_used(self) -> None:
        code, token, _ = resolve(ENVIRONMENT_NAME="release", APP_TOKEN="app-token")
        self.assertEqual((code, token), (0, "app-token"))

    def test_no_key_fails_instead_of_falling_back(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn("::error", stdout)
        self.assertIn(
            "(missing: the variable RELEASE_PLEASE_CLIENT_ID and the secret RELEASE_PLEASE_PRIVATE_KEY)",
            stdout,
        )
        self.assertIn('Environment "release"', stdout)

    def test_a_client_id_without_a_key_fails_and_names_the_key(self) -> None:
        code, token, stdout = resolve(ENVIRONMENT_NAME="release", APP_CLIENT_ID="Iv1.x")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")
        self.assertIn("(missing: the secret RELEASE_PLEASE_PRIVATE_KEY)", stdout)

    def test_a_passed_token_does_not_stand_in_for_the_app(self) -> None:
        code, token, _ = resolve(ENVIRONMENT_NAME="release", PASSED_TOKEN="passed")
        self.assertNotEqual(code, 0)
        self.assertEqual(token, "")

    def test_no_secret_value_is_printed(self) -> None:
        _, _, stdout = resolve(ENVIRONMENT_NAME="release", APP_CLIENT_ID="Iv1.secretish")
        self.assertNotIn("Iv1.secretish", stdout)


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
