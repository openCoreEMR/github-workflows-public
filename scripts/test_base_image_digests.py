"""Tests for base_image_digests.py.

Run with `python3 -m unittest discover -s scripts`. The registry is faked; the
`dockerfiles` tests use the real git.
"""

from __future__ import annotations

import base64
import email.message
import http.client
import io
import json
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import base_image_digests as bid

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64
PYTHON = f"python:3.12.16-slim@{OLD}"
UV = f"ghcr.io/astral-sh/uv:0.9.30-python3.12-trixie-slim@{OLD}"


class FakeRegistry:
    """Answers with a fixed digest per (host, repository, tag), and counts the questions."""

    def __init__(self, digests: dict[tuple[str, str, str], str]) -> None:
        self.digests = digests
        self.asked: list[tuple[str, str, str]] = []

    def __call__(self, host: str, repository: str, tag: str) -> str:
        self.asked.append((host, repository, tag))
        key = (host, repository, tag)
        if key not in self.digests:
            raise bid.RegistryError(f"{key}: 404")
        return self.digests[key]


PYTHON_KEY = ("registry-1.docker.io", "library/python", "3.12.16-slim")
UV_KEY = ("ghcr.io", "astral-sh/uv", "0.9.30-python3.12-trixie-slim")


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return Path(name)


class ParsePinTest(unittest.TestCase):
    def test_a_tag_and_digest_parse(self) -> None:
        for token, name, tag in (
            (PYTHON, "python", "3.12.16-slim"),
            (UV, "ghcr.io/astral-sh/uv", "0.9.30-python3.12-trixie-slim"),
            (f"localhost:5000/team/app:1.0@{OLD}", "localhost:5000/team/app", "1.0"),
            (f"docker.io/library/python:3.12.16@{OLD}", "docker.io/library/python", "3.12.16"),
        ):
            with self.subTest(token=token):
                self.assertEqual(bid.parse_pin(token), bid.Pin(name, tag, OLD))

    def test_anything_but_a_tag_and_full_digest_is_refused(self) -> None:
        for token in (
            "python:3.12.16-slim",
            f"python@{OLD}",
            f"localhost:5000/app@{OLD}",
            "python:3.12.16-slim@sha256:abc",
            f"python:3.12.16-slim@sha512:{'a' * 128}",
            f"python:${{TAG}}@{OLD}",
            "busybox@${BUSYBOX_DIGEST}",
            f"Python:3.12.16@{OLD}",
            f"python:-bad@{OLD}",
        ):
            with self.subTest(token=token):
                self.assertIsNone(bid.parse_pin(token))


class LocationTest(unittest.TestCase):
    def test_each_name_resolves_to_its_registry(self) -> None:
        for name, expected in (
            ("python", ("registry-1.docker.io", "library/python")),
            ("docker.io/library/python", ("registry-1.docker.io", "library/python")),
            ("index.docker.io/python", ("registry-1.docker.io", "library/python")),
            ("someone/tool", ("registry-1.docker.io", "someone/tool")),
            ("ghcr.io/astral-sh/uv", ("ghcr.io", "astral-sh/uv")),
            ("localhost:5000/app", ("localhost:5000", "app")),
            ("localhost/app", ("localhost", "app")),
        ):
            with self.subTest(name=name):
                self.assertEqual(bid.Pin(name, "1", OLD).location(), expected)


class FromInstructionsTest(unittest.TestCase):
    def test_flags_stages_case_and_continuations(self) -> None:
        text = (
            "# syntax=docker/dockerfile:1\n"
            f"FROM --platform=$BUILDPLATFORM {UV} AS build\n"
            "from build\n"
            "FROM \\\n"
            "    # a comment inside the instruction\n"
            f"    --platform=linux/amd64 \\\n"
            f"    {PYTHON} \\\n"
            "    AS runtime\n"
        )
        self.assertEqual(
            bid.from_instructions(text),
            [
                bid.FromInstruction(1, UV, "build"),
                bid.FromInstruction(2, "build", None),
                bid.FromInstruction(6, PYTHON, "runtime"),
            ],
        )

    def test_comments_and_heredoc_bodies_are_not_instructions(self) -> None:
        text = (
            f"# FROM {UV}\n"
            f"FROM {PYTHON}\n"
            "RUN --mount=type=cache,target=/a \\\n"
            "    --mount=type=cache,target=/b <<EOF\n"
            f"FROM {UV}\n"
            "EOF\n"
            "COPY <<-'CONF' /etc/app.conf\n"
            f"\tFROM {UV}\n"
            "\tCONF\n"
            "FROM scratch\n"
        )
        self.assertEqual(
            [instruction.image for instruction in bid.from_instructions(text)],
            [PYTHON, "scratch"],
        )

    def test_an_escape_attached_to_a_word_continues_the_line(self) -> None:
        text = (
            f"FROM {PYTHON}\\\n"
            "    AS runtime\n"
            f"FROM {UV}\\ \t\n"
            "\n"
            "    AS build\n"
            "RUN echo C:\\\\\n"
            f"FROM {UV}\n"
        )
        self.assertEqual(
            bid.from_instructions(text),
            [
                bid.FromInstruction(0, PYTHON, "runtime"),
                bid.FromInstruction(2, UV, "build"),
                bid.FromInstruction(6, UV, None),
            ],
        )

    def test_only_a_dash_heredoc_strips_tabs_from_its_terminator(self) -> None:
        text = (
            "COPY <<EOF /etc/plain.conf\n"
            "\tEOF\n"
            f"FROM {UV}\n"
            "EOF\n"
            "RUN <<-END-OF-SCRIPT\n"
            f"FROM {UV}\n"
            "\t\tEND-OF-SCRIPT\n"
            f"FROM {PYTHON}\n"
        )
        self.assertEqual(
            [instruction.image for instruction in bid.from_instructions(text)],
            [PYTHON],
        )

    def test_only_run_copy_and_add_open_a_heredoc(self) -> None:
        text = (
            "ENV MARKER <<EOF\n"
            "ENV OTHER=<<EOF\n"
            'RUN ["sh", "-c", "cat <<EOF"]\n'
            f"FROM {PYTHON}\n"
            "run [ -f /etc/os-release ] && cat <<EOF\n"
            f"FROM {UV}\n"
            "EOF\n"
            "ONBUILD ADD <<EOF /x\n"
            f"FROM {UV}\n"
            "EOF\n"
            "FROM scratch\n"
        )
        self.assertEqual(
            [instruction.image for instruction in bid.from_instructions(text)],
            [PYTHON, "scratch"],
        )


class CheckTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_a_moved_tag_rewrites_only_its_from_line(self) -> None:
        text = f"# Pinned: {PYTHON}\nFROM {UV} AS build\nFROM {PYTHON} AS runtime\n"
        path = write(self.root, "Dockerfile", text)
        registry = FakeRegistry({PYTHON_KEY: NEW, UV_KEY: OLD})

        report = bid.check([path], self.root, registry)

        expected = text.replace(f"FROM {PYTHON}", f"FROM python:3.12.16-slim@{NEW}")
        self.assertEqual((self.root / path).read_text(encoding="utf-8"), expected)
        self.assertEqual(
            report.refreshes,
            [bid.Refresh("python:3.12.16-slim", (OLD,), NEW, ("Dockerfile",))],
        )
        self.assertEqual((report.pins, report.errors, report.skipped), (2, [], []))

    def test_an_unchanged_file_keeps_its_bytes(self) -> None:
        path = write(self.root, "Dockerfile", f"FROM {PYTHON}\r\nRUN true\r\n")
        before = (self.root / path).read_bytes()
        stat = (self.root / path).stat()

        report = bid.check([path], self.root, FakeRegistry({PYTHON_KEY: OLD}))

        self.assertEqual(report.refreshes, [])
        self.assertEqual((self.root / path).read_bytes(), before)
        self.assertEqual((self.root / path).stat().st_mtime_ns, stat.st_mtime_ns)

    def test_a_file_that_is_not_utf8_is_an_error_and_the_rest_still_move(self) -> None:
        binary = Path("Dockerfile.d/logo.png")
        (self.root / binary).parent.mkdir()
        (self.root / binary).write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
        path = write(self.root, "Dockerfile", f"FROM {PYTHON}\n")

        report = bid.check([binary, path], self.root, FakeRegistry({PYTHON_KEY: NEW}))

        self.assertEqual([refresh.paths for refresh in report.refreshes], [("Dockerfile",)])
        self.assertEqual([where for where, _ in report.errors], ["Dockerfile.d/logo.png"])
        self.assertEqual((self.root / binary).read_bytes(), b"\x89PNG\r\n\x1a\n\xff\xfe")

    def test_a_malformed_registry_answer_is_an_error_and_the_rest_still_move(self) -> None:
        path = write(self.root, "Dockerfile", f"FROM {UV} AS build\nFROM {PYTHON}\n")
        registry = FakeRegistry({PYTHON_KEY: NEW})

        def resolve(host: str, repository: str, tag: str) -> str:
            if (host, repository, tag) == UV_KEY:
                raise http.client.BadStatusLine("HTTP/1.1 ???")
            return registry(host, repository, tag)

        report = bid.check([path], self.root, resolve)

        self.assertEqual([refresh.image for refresh in report.refreshes], ["python:3.12.16-slim"])
        self.assertEqual([reference for reference, _ in report.errors], [UV])

    def test_a_moved_pin_keeps_every_line_ending(self) -> None:
        path = write(self.root, "Dockerfile", f"# keep\r\nFROM {PYTHON}\r\nRUN true\rRUN false\n")

        bid.check([path], self.root, FakeRegistry({PYTHON_KEY: NEW}))

        moved = PYTHON.replace(OLD, NEW)
        self.assertEqual(
            (self.root / path).read_bytes(),
            f"# keep\r\nFROM {moved}\r\nRUN true\rRUN false\n".encode(),
        )

    def test_stages_and_scratch_are_silent_but_unpinned_bases_are_listed(self) -> None:
        text = (
            "ARG BUSYBOX_DIGEST\n"
            f"FROM {PYTHON} AS base\n"
            "FROM base AS runtime\n"
            "FROM scratch AS empty\n"
            "FROM busybox@${BUSYBOX_DIGEST}\n"
            "FROM python:3.12-slim\n"
            "FROM later AS later\n"
        )
        path = write(self.root, "sub/Dockerfile.x", text)

        report = bid.check([path], self.root, FakeRegistry({PYTHON_KEY: OLD}))

        self.assertEqual(
            report.skipped,
            [
                ("sub/Dockerfile.x:5", "busybox@${BUSYBOX_DIGEST}"),
                ("sub/Dockerfile.x:6", "python:3.12-slim"),
                ("sub/Dockerfile.x:7", "later"),
            ],
        )

    def test_one_image_in_two_files_is_asked_once_and_listed_once(self) -> None:
        first = write(self.root, "Dockerfile", f"FROM {PYTHON}\n")
        second = write(self.root, "tools/Dockerfile", f"FROM python:3.12.16-slim@{OTHER}\n")
        registry = FakeRegistry({PYTHON_KEY: NEW})

        report = bid.check([first, second], self.root, bid.resolver_cache(registry))

        self.assertEqual(registry.asked, [PYTHON_KEY])
        self.assertEqual(
            report.refreshes,
            [
                bid.Refresh(
                    "python:3.12.16-slim", (OLD, OTHER), NEW, ("Dockerfile", "tools/Dockerfile")
                )
            ],
        )
        for path in (first, second):
            self.assertIn(NEW, (self.root / path).read_text(encoding="utf-8"))

    def test_a_failed_lookup_is_reported_and_the_rest_still_move(self) -> None:
        path = write(self.root, "Dockerfile", f"FROM {UV} AS build\nFROM {PYTHON}\n")

        report = bid.check([path], self.root, FakeRegistry({PYTHON_KEY: NEW}))

        self.assertEqual([refresh.image for refresh in report.refreshes], ["python:3.12.16-slim"])
        self.assertEqual([reference for reference, _ in report.errors], [UV])
        self.assertIn(UV, (self.root / path).read_text(encoding="utf-8"))


def git(*arguments: str) -> None:
    subprocess.run(["git", *arguments], check=True)  # noqa: S603, S607 - fixed test arguments


class DockerfilesTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        git("init", "-q", str(self.root))

    def test_tracked_files_matching_the_pathspecs(self) -> None:
        for name in ("Dockerfile", "a/b/Dockerfile.ci", "Containerfile", "docs/Dockerfile.md"):
            write(self.root, name, "FROM scratch\n")
        write(self.root, "untracked/Dockerfile", "")
        git("-C", str(self.root), "add", "-A")
        git("-C", str(self.root), "rm", "-q", "--cached", "-r", "untracked")

        found = bid.dockerfiles(self.root, ["Dockerfile*", "**/Dockerfile*"])

        self.assertEqual(
            sorted(found),
            [Path("Dockerfile"), Path("a/b/Dockerfile.ci"), Path("docs/Dockerfile.md")],
        )

    def test_a_symlink_is_refused(self) -> None:
        write(self.root, "real", "FROM scratch\n")
        (self.root / "Dockerfile").symlink_to("real")
        git("-C", str(self.root), "add", "-A")

        with self.assertRaisesRegex(ValueError, "symlink"):
            bid.dockerfiles(self.root, ["Dockerfile*"])


class BearerTokenTest(unittest.TestCase):
    CHALLENGE = (
        'Bearer realm="https://auth.docker.io/token",service="registry.docker.io",'
        'scope="repository:library/python:pull"'
    )

    def test_the_challenge_is_traded_for_a_token(self) -> None:
        urls: list[str] = []

        def fetch(url: str) -> bytes:
            urls.append(url)
            return b'{"token": "t0k"}'

        self.assertEqual(bid.bearer_token(self.CHALLENGE, fetch), "t0k")
        self.assertEqual(
            urls,
            [
                "https://auth.docker.io/token?service=registry.docker.io"
                "&scope=repository%3Alibrary%2Fpython%3Apull"
            ],
        )

    def test_access_token_is_accepted(self) -> None:
        token = bid.bearer_token(self.CHALLENGE, lambda _url: b'{"access_token": "a"}')
        self.assertEqual(token, "a")

    def test_bad_challenges_and_answers_are_refused(self) -> None:
        for challenge, answer in (
            ('Basic realm="registry"', b"{}"),
            ('Bearer realm="http://auth.example.com/token"', b'{"token": "t"}'),
            ('Bearer service="x"', b'{"token": "t"}'),
            (self.CHALLENGE, b'{"token": ""}'),
            (self.CHALLENGE, b"[]"),
        ):
            with (
                self.subTest(challenge=challenge, answer=answer),
                self.assertRaises(bid.RegistryError),
            ):
                bid.bearer_token(challenge, answering(answer))


def answering(answer: bytes) -> Callable[[str], bytes]:
    """A fetch that returns the same answer for any URL."""
    return lambda _url: answer


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        super().__init__(body)
        self.headers = email.message.Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value


def http_error(url: str, code: int, headers: dict[str, str]) -> urllib.error.HTTPError:
    message = email.message.Message()
    for key, value in headers.items():
        message[key] = value
    return urllib.error.HTTPError(url, code, "error", message, io.BytesIO())


class HttpsOnlyRedirectsTest(unittest.TestCase):
    URL = "https://ghcr.io/v2/astral-sh/uv/manifests/0.9.30"

    def redirect(self, newurl: str) -> urllib.request.Request | None:
        request = urllib.request.Request(
            self.URL, headers={"Authorization": "Bearer t0k"}, method="HEAD"
        )
        return bid._HttpsOnlyRedirects().redirect_request(
            request, io.BytesIO(), 307, "Temporary Redirect", email.message.Message(), newurl
        )

    def test_a_redirect_to_another_host_drops_the_token(self) -> None:
        new = self.redirect("https://pkg-containers.githubusercontent.com/blob")
        assert new is not None
        self.assertEqual(new.full_url, "https://pkg-containers.githubusercontent.com/blob")
        self.assertIsNone(new.get_header("Authorization"))

    def test_a_redirect_on_the_same_host_keeps_the_token(self) -> None:
        new = self.redirect("https://ghcr.io/v2/astral-sh/uv/manifests/sha256:abc")
        assert new is not None
        self.assertEqual(new.get_header("Authorization"), "Bearer t0k")

    def test_a_redirect_off_https_is_refused(self) -> None:
        for newurl in ("http://ghcr.io/v2/x", "ftp://example.com/x"):
            with self.subTest(newurl=newurl), self.assertRaises(bid.RegistryError):
                self.redirect(newurl)


class RegistryResolverTest(unittest.TestCase):
    URL = "https://ghcr.io/v2/astral-sh/uv/manifests/0.9.30-python3.12-trixie-slim"
    CHALLENGE = 'Bearer realm="https://ghcr.io/token",service="ghcr.io",scope="x"'

    def resolve_with(self, answers: Sequence[object]) -> tuple[str, list[Any]]:
        requests: list[Any] = []
        pending = list(answers)

        def open_(request: Any, timeout: float) -> FakeResponse:
            requests.append(request)
            answer = pending.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if not isinstance(answer, FakeResponse):
                raise TypeError(answer)
            return answer

        opener = mock.Mock(open=open_)
        with mock.patch.object(urllib.request, "build_opener", return_value=opener):
            digest = bid.registry_resolver()(*UV_KEY)
        return digest, requests

    def test_an_anonymous_token_is_fetched_on_401(self) -> None:
        digest, requests = self.resolve_with(
            [
                http_error(self.URL, 401, {"WWW-Authenticate": self.CHALLENGE}),
                FakeResponse(json.dumps({"token": "t0k"}).encode()),
                FakeResponse(headers={"Docker-Content-Digest": NEW}),
            ]
        )
        self.assertEqual(digest, NEW)
        head = requests[2]
        self.assertEqual((head.get_method(), head.full_url), ("HEAD", self.URL))
        self.assertEqual(head.get_header("Authorization"), "Bearer t0k")
        self.assertTrue(
            head.get_header("Accept").startswith("application/vnd.oci.image.index.v1+json")
        )

    def test_a_public_answer_needs_no_token(self) -> None:
        digest, requests = self.resolve_with([FakeResponse(headers={"Docker-Content-Digest": NEW})])
        self.assertEqual(digest, NEW)
        self.assertIsNone(requests[0].get_header("Authorization"))

    def test_errors_and_bad_digests_raise(self) -> None:
        for answers in (
            [http_error(self.URL, 404, {})],
            [
                http_error(self.URL, 401, {"WWW-Authenticate": self.CHALLENGE}),
                FakeResponse(b'{"token": "t"}'),
                http_error(self.URL, 401, {}),
            ],
            [FakeResponse(headers={})],
            [FakeResponse(headers={"Docker-Content-Digest": "sha256:abc"})],
        ):
            with self.subTest(answers=answers), self.assertRaises(bid.RegistryError):
                self.resolve_with(answers)


REFRESH = bid.Refresh("python:3.12.16-slim", (OLD,), NEW, ("Dockerfile", "tools/Dockerfile"))
UV_REFRESH = bid.Refresh("ghcr.io/astral-sh/uv:0.9.30", (OLD,), NEW, ("Dockerfile",))


class TextTest(unittest.TestCase):
    def test_the_title_names_the_images_until_they_do_not_fit(self) -> None:
        self.assertEqual(
            bid.title("fix(deps)", [REFRESH]),
            "fix(deps): refresh the base image digest of python:3.12.16-slim",
        )
        many = [
            bid.Refresh(f"registry.example.com/{'x' * 60}:{i}", (OLD,), NEW, ("D",))
            for i in range(5)
        ]
        title = bid.title("fix(deps)", many)
        self.assertEqual(title, "fix(deps): refresh 5 base image digests")
        self.assertLessEqual(len(title), bid.MAX_TITLE_CHARS)

    def test_the_body_lists_each_move(self) -> None:
        body = bid.pr_body([REFRESH, UV_REFRESH])
        self.assertIn(
            f"- `python:3.12.16-slim` in `Dockerfile`, `tools/Dockerfile`: `{OLD}` → `{NEW}`",
            body,
        )
        self.assertIn("`ghcr.io/astral-sh/uv:0.9.30` in `Dockerfile`", body)

    def test_the_summary_lists_moves_failures_and_skips(self) -> None:
        report = bid.Report(
            pins=3,
            refreshes=[REFRESH],
            skipped=[("Dockerfile:4", "python:3.12-slim")],
            errors=[(UV, "404")],
        )
        text = bid.summary(report)
        self.assertTrue(text.startswith("Checked 3 pinned base images: 1 moved, 1 failed."))
        self.assertIn(f"- failed `{UV}`: 404", text)
        self.assertIn("- skipped `python:3.12-slim` at Dockerfile:4", text)


class PlanTest(unittest.TestCase):
    def test_the_plan_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            plan = Path(scratch) / "plan.json"
            bid.write_plan(plan, bid.Report(refreshes=[REFRESH, UV_REFRESH]))
            self.assertEqual(bid.read_plan(plan), [REFRESH, UV_REFRESH])


class PublishTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        write(self.root, "Dockerfile", "FROM new\n")
        write(self.root, "tools/Dockerfile", "FROM tools\n")
        self.calls: list[tuple[str, str, Any]] = []

    def api(self, method: str, path: str, payload: Any) -> object:
        self.calls.append((method, path, payload))
        answers: dict[str, object] = {
            "/repos/o/r/git/blobs": {"sha": f"blob{len(self.calls)}"},
            "/repos/o/r/git/commits/parent": {"sha": "parent", "tree": {"sha": "basetree"}},
            "/repos/o/r/git/trees": {"sha": "tree"},
            "/repos/o/r/git/commits": {"sha": "commit"},
            "/repos/o/r/git/refs": {"ref": "x"},
            "/repos/o/r/pulls": {"number": 7},
        }
        return answers[path]

    def publish(self, refreshes: list[bid.Refresh]) -> int:
        return bid.publish(
            refreshes,
            self.root,
            self.api,
            repository="o/r",
            branch="base-image-digests/refresh-1-1",
            base="main",
            parent="parent",
            title_prefix="fix(deps)",
        )

    def test_each_file_is_committed_once_on_a_new_branch(self) -> None:
        self.assertEqual(self.publish([REFRESH, UV_REFRESH]), 7)

        blobs = [payload for method, path, payload in self.calls if path.endswith("/blobs")]
        self.assertEqual(
            [base64.b64decode(blob["content"]) for blob in blobs],
            [b"FROM new\n", b"FROM tools\n"],
        )
        tree = next(payload for _, path, payload in self.calls if path.endswith("/trees"))
        self.assertEqual(tree["base_tree"], "basetree")
        self.assertEqual(
            [entry["path"] for entry in tree["tree"]], ["Dockerfile", "tools/Dockerfile"]
        )
        commit = next(payload for _, path, payload in self.calls if path.endswith("/commits"))
        self.assertEqual(commit["parents"], ["parent"])
        ref = next(payload for _, path, payload in self.calls if path.endswith("/refs"))
        self.assertEqual(ref, {"ref": "refs/heads/base-image-digests/refresh-1-1", "sha": "commit"})
        pull = self.calls[-1][2]
        self.assertEqual((pull["head"], pull["base"]), ("base-image-digests/refresh-1-1", "main"))
        self.assertTrue(pull["title"].startswith("fix(deps): refresh the base image digest of"))

    def test_nothing_to_publish_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.publish([])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
