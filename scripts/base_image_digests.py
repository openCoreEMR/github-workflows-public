#!/usr/bin/env python3
"""Move each Dockerfile base image pinned as `tag@digest` to the digest its tag names now.

base-image-digests.yml runs this on a schedule. Upstream rebuilds a tag such as
`python:3.12.16-slim` for OS security fixes, and later for a new Debian
release, without changing the tag. A `FROM` line that pins `tag@digest` then
keeps building the old bytes. Dependabot proposes a new digest under an
unchanged tag only while GitHub leaves an experiment off
(`docker_digest_only_update_suppression` in dependabot-core), so this does not
rely on it.

`check` reads every `FROM` reference in the given Dockerfiles. For each one
written `[registry/]repository:tag@sha256:<hex>`, it asks the registry which
digest the tag names now, with a HEAD request, which Docker Hub does not count
against its pull limit. It rewrites the pins that moved and writes a plan.
References with no tag, no digest, or a build argument in them are skipped and
listed in the summary. `publish` commits the rewritten files through the GitHub
API to a new branch and opens a pull request from it; the workflow skips that
while an earlier one is still open. Building the image checks the new digest:
BuildKit refuses bytes that do not match it.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import logging
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import NamedTuple

GITHUB_API = "https://api.github.com"
USER_AGENT = "openCoreEMR-base-image-digests"
REQUEST_TIMEOUT_S = 30
GIT_TIMEOUT_S = 60
# A token answer is a small JSON object; refuse anything far past that.
MAX_TOKEN_BYTES = 64 * 1024
REGULAR_FILE_MODE = "100644"
EXECUTABLE_FILE_MODE = "100755"
# GitHub refuses a longer pull request title with a 422.
MAX_TITLE_CHARS = 256
DOCKER_HUB_HOSTS = frozenset({"docker.io", "index.docker.io", "registry-1.docker.io"})
DOCKER_HUB_API_HOST = "registry-1.docker.io"
# Index types first, so a multi-platform tag answers with its index digest.
MANIFEST_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
NAME_RE = re.compile(r"^[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]+(?::[0-9]+)?$")
# BuildKit's Dockerfile parser (frontend/dockerfile/parser/parser.go) sets
# these: an escape not itself escaped continues the line, a heredoc is one
# whole word, `<<-` alone strips tabs before the terminator, and only ADD,
# COPY and RUN (ONBUILD too) open one.
CONTINUATION_RE = re.compile(r"(?<!\\)\\[ \t]*$")
HEREDOC_RE = re.compile(r"[0-9]*<<(-?)([\"']?)([^<\s\"']+)\2")
HEREDOC_INSTRUCTIONS = frozenset({"ADD", "COPY", "RUN"})
CHALLENGE_PARAM_RE = re.compile(r'(\w+)="([^"]*)"')

logger = logging.getLogger("base_image_digests")

# (host, repository, tag) -> the digest the tag names now.
Resolver = Callable[[str, str, str], str]
# (method, path, payload) -> the decoded JSON answer, or None when it has no body.
Api = Callable[[str, str, Mapping[str, object] | None], object]


class RegistryError(RuntimeError):
    """A registry did not say which digest a tag names."""


class ApiError(RuntimeError):
    """The GitHub API refused a call."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect off https, and keep a token on its own host."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RegistryError(f"{req.full_url} redirected off https to {newurl}")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)  # type: ignore[arg-type]
        if new is not None and urllib.parse.urlsplit(newurl).netloc != req.host:
            new.remove_header("Authorization")
        return new


@dataclass(frozen=True, slots=True)
class Pin:
    """A base image reference written `[registry/]repository:tag@digest`."""

    name: str
    tag: str
    digest: str

    @property
    def image(self) -> str:
        return f"{self.name}:{self.tag}"

    @property
    def reference(self) -> str:
        return f"{self.image}@{self.digest}"

    def location(self) -> tuple[str, str]:
        """The registry host to ask, and the repository path on it."""
        first, _, rest = self.name.partition("/")
        has_host = rest != "" and ("." in first or ":" in first or first == "localhost")
        host, repository = (first, rest) if has_host else ("docker.io", self.name)
        if host in DOCKER_HUB_HOSTS:
            # Docker Hub's official images live under library/.
            return DOCKER_HUB_API_HOST, repository if "/" in repository else f"library/{repository}"
        return host, repository


class FromInstruction(NamedTuple):
    """A `FROM`: the 0-based line its image is on, the image, and its `AS` name."""

    line: int
    image: str
    stage: str | None


@dataclass(frozen=True, slots=True)
class Refresh:
    """One image whose tag names a new digest, and every file that pins it."""

    image: str
    old: tuple[str, ...]
    new: str
    paths: tuple[str, ...]


@dataclass(slots=True)
class Report:
    pins: int = 0
    refreshes: list[Refresh] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def parse_pin(token: str) -> Pin | None:
    """The pin a `FROM` image token names, or None when it is not `name:tag@digest`."""
    if "$" in token:
        return None
    image, at, digest = token.partition("@")
    name, colon, tag = image.rpartition(":")
    if not (at and colon) or "/" in tag or DIGEST_RE.match(digest) is None:
        return None
    host, slash, path = name.partition("/")
    if slash and ("." in host or ":" in host or host == "localhost"):
        valid_name = HOST_RE.match(host) is not None and NAME_RE.match(path) is not None
    else:
        valid_name = NAME_RE.match(name) is not None
    if not valid_name or TAG_RE.match(tag) is None:
        return None
    return Pin(name=name, tag=tag, digest=digest)


def from_instructions(text: str) -> list[FromInstruction]:
    """Each `FROM` in a Dockerfile, skipping comments and heredoc bodies."""
    found: list[FromInstruction] = []
    # Each open heredoc's terminator, and whether it strips leading tabs.
    heredocs: list[tuple[str, bool]] = []
    # The current instruction's words, each with its line number.
    words: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines()):
        if heredocs:
            name, strips_tabs = heredocs[0]
            if (line.lstrip("\t") if strips_tabs else line) == name:
                heredocs.pop(0)
            continue
        # Docker drops comment lines, and blank lines inside an instruction.
        if line.lstrip().startswith("#") or (words and not line.strip()):
            continue
        body, continued = CONTINUATION_RE.subn("", line)
        words += [(number, word) for word in body.split()]
        if not words or continued:
            continue
        keyword, *arguments = words
        if keyword[1].upper() == "ONBUILD" and arguments:
            keyword, *arguments = arguments
        if keyword[1].upper() == "FROM":
            image_words = [word for word in arguments if not word[1].startswith("--")]
            if image_words:
                found.append(_from_instruction(image_words))
        elif keyword[1].upper() in HEREDOC_INSTRUCTIONS:
            # A heredoc body starts after the instruction's last line.
            matches = (HEREDOC_RE.fullmatch(word) for _, word in arguments)
            heredocs += [(match[3], match[1] == "-") for match in matches if match]
        words = []
    return found


def _from_instruction(words: Sequence[tuple[int, str]]) -> FromInstruction:
    (number, image), *rest = words
    stage = rest[1][1] if len(rest) == 2 and rest[0][1].lower() == "as" else None
    return FromInstruction(number, image, stage)


def resolver_cache(resolve: Resolver) -> Resolver:
    """Ask the registry about each image once, however many files pin it."""
    answers: dict[tuple[str, str, str], str] = {}

    def cached(host: str, repository: str, tag: str) -> str:
        key = (host, repository, tag)
        if key not in answers:
            answers[key] = resolve(host, repository, tag)
        return answers[key]

    return cached


def check(paths: Sequence[Path], root: Path, resolve: Resolver) -> Report:
    """Rewrite every pin whose tag names a new digest, and report each outcome."""
    report = Report()
    found: dict[str, tuple[str, list[str], list[str]]] = {}
    for path in paths:
        # Bytes in and out, so every line keeps its own ending (CRLF too). publish
        # commits the checkout's bytes, so this holds where git stores what it
        # checks out, not under a .gitattributes eol conversion.
        content = (root / path).read_bytes()
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as error:
            # A broad pathspec can match a binary file; the rest still get checked.
            report.errors.append((str(path), f"not UTF-8 text: {error.reason}"))
            logger.error("Could not read %s as UTF-8: %s", path, error.reason)
            continue
        lines = text.splitlines(keepends=True)
        changed = False
        # An earlier stage is not a base image, and neither is the empty one.
        stages = {"scratch"}
        for number, token, stage in from_instructions(text):
            is_stage = token.lower() in stages
            if stage is not None:
                stages.add(stage.lower())
            if is_stage:
                continue
            pin = parse_pin(token)
            if pin is None:
                report.skipped.append((f"{path}:{number + 1}", token))
                continue
            report.pins += 1
            try:
                new = resolve(*pin.location(), pin.tag)
            except (RegistryError, OSError, ValueError, http.client.HTTPException) as error:
                report.errors.append((pin.reference, str(error)))
                logger.error("Could not resolve %s: %s", pin.image, error)
                continue
            if new == pin.digest:
                continue
            lines[number] = lines[number].replace(pin.reference, f"{pin.image}@{new}", 1)
            changed = True
            _, olds, files = found.setdefault(pin.image, (new, [], []))
            olds.append(pin.digest)
            files.append(str(path))
        if changed:
            (root / path).write_bytes("".join(lines).encode("utf-8"))
    report.refreshes = [
        Refresh(image, tuple(dict.fromkeys(olds)), new, tuple(dict.fromkeys(files)))
        for image, (new, olds, files) in found.items()
    ]
    return report


def dockerfiles(root: Path, patterns: Sequence[str]) -> list[Path]:
    """The tracked files matching the git pathspecs, refusing a symlink."""
    result = subprocess.run(  # noqa: S603 - fixed git arguments; pathspecs from the caller
        ["git", "-C", str(root), "ls-files", "-z", "--", *patterns],  # noqa: S607
        capture_output=True,
        check=True,
        timeout=GIT_TIMEOUT_S,
    )
    paths = [Path(name) for name in result.stdout.decode().split("\0") if name]
    for path in paths:
        if (root / path).is_symlink():
            raise ValueError(f"{path} is a symlink; the commit would name the link")
    return paths


def bearer_token(challenge: str, fetch: Callable[[str], bytes]) -> str:
    """Trade a `WWW-Authenticate: Bearer` challenge for an anonymous pull token."""
    scheme, _, params = challenge.partition(" ")
    if scheme.lower() != "bearer":
        raise RegistryError(f"unsupported auth challenge: {challenge}")
    values = dict(CHALLENGE_PARAM_RE.findall(params))
    realm = values.pop("realm", "")
    if urllib.parse.urlsplit(realm).scheme != "https":
        raise RegistryError(f"the token realm is not https: {realm!r}")
    answer = json.loads(fetch(f"{realm}?{urllib.parse.urlencode(values)}"))
    token = (
        (answer.get("token") or answer.get("access_token")) if isinstance(answer, dict) else None
    )
    if not isinstance(token, str) or token == "":
        raise RegistryError(f"{realm} returned no token")
    return token


def registry_resolver() -> Resolver:
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)

    def fetch(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - https checked
        with opener.open(request, timeout=REQUEST_TIMEOUT_S) as response:
            body: bytes = response.read(MAX_TOKEN_BYTES + 1)
        if len(body) > MAX_TOKEN_BYTES:
            raise RegistryError(f"{url}: token answer too large")
        return body

    def head(url: str, token: str | None) -> str:
        headers = {"Accept": ", ".join(MANIFEST_TYPES), "User-Agent": USER_AGENT}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, headers=headers, method="HEAD")  # noqa: S310 - https
        with opener.open(request, timeout=REQUEST_TIMEOUT_S) as response:
            return str(response.headers.get("Docker-Content-Digest", ""))

    def resolve(host: str, repository: str, tag: str) -> str:
        url = f"https://{host}/v2/{repository}/manifests/{urllib.parse.quote(tag)}"
        try:
            digest = head(url, None)
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise RegistryError(f"{url}: {error}") from error
            challenge = error.headers.get("WWW-Authenticate", "")
            try:
                digest = head(url, bearer_token(challenge, fetch))
            except urllib.error.HTTPError as retry_error:
                raise RegistryError(f"{url}: {retry_error}") from retry_error
        if DIGEST_RE.match(digest) is None:
            raise RegistryError(f"{url}: no sha256 Docker-Content-Digest in the answer")
        return digest

    return resolve


def summary(report: Report) -> str:
    lines = [
        f"Checked {report.pins} pinned base images: {len(report.refreshes)} moved,"
        f" {len(report.errors)} failed.",
        "",
    ]
    lines += [f"- moved `{refresh.image}` to `{refresh.new}`" for refresh in report.refreshes]
    lines += [f"- failed `{reference}`: {detail}" for reference, detail in report.errors]
    lines += [
        f"- skipped `{token}` at {where}: not `name:tag@sha256:…`"
        for where, token in report.skipped
    ]
    return "\n".join(lines) + "\n"


def change_list(refreshes: Sequence[Refresh]) -> str:
    return "\n".join(
        f"- `{refresh.image}` in {', '.join(f'`{path}`' for path in refresh.paths)}:"
        f" `{', '.join(refresh.old)}` → `{refresh.new}`"
        for refresh in refreshes
    )


def pr_body(refreshes: Sequence[Refresh]) -> str:
    return "\n\n".join(
        [
            "Upstream rebuilt these base image tags, so each tag now names a different"
            " digest. The base-image-digests workflow moved the pins; nobody edited them by"
            " hand. A rebuild under the same tag usually carries OS security fixes, and can"
            " carry a new Debian release when the tag names none.",
            "BuildKit checks the pulled bytes against the new digest, and this"
            " repository's checks decide whether the image still builds and passes. When"
            " they pass, merge it. While this pull request is open, later runs open no"
            " other.",
            change_list(refreshes),
        ]
    )


def title(prefix: str, refreshes: Sequence[Refresh]) -> str:
    """Name the moved images, or count them when the names would not fit."""
    images = ", ".join(refresh.image for refresh in refreshes)
    named = f"{prefix}: refresh the base image digest of {images}"
    if len(named) <= MAX_TITLE_CHARS:
        return named
    return f"{prefix}: refresh {len(refreshes)} base image digests"


def _file_mode(path: Path) -> str:
    return EXECUTABLE_FILE_MODE if path.stat().st_mode & 0o111 else REGULAR_FILE_MODE


def publish(
    refreshes: Sequence[Refresh],
    root: Path,
    api: Api,
    *,
    repository: str,
    branch: str,
    base: str,
    parent: str,
    title_prefix: str,
) -> int:
    """Commit the rewritten files onto `parent` on a new branch, and open a pull request.

    Creating the ref fails when the branch exists, so no run ever moves a branch
    someone else may be using.
    """
    if not refreshes:
        raise ValueError("nothing to publish")
    entries = []
    for name in dict.fromkeys(path for refresh in refreshes for path in refresh.paths):
        path = root / name
        content = base64.b64encode(path.read_bytes()).decode()
        blob = api(
            "POST", f"/repos/{repository}/git/blobs", {"content": content, "encoding": "base64"}
        )
        entries.append({"path": name, "mode": _file_mode(path), "type": "blob", "sha": _sha(blob)})
    parent_commit = api("GET", f"/repos/{repository}/git/commits/{parent}", None)
    tree_sha = _sha(_field(parent_commit, "tree"))
    tree = api("POST", f"/repos/{repository}/git/trees", {"base_tree": tree_sha, "tree": entries})
    message = f"{title(title_prefix, refreshes)}\n\n{change_list(refreshes)}\n"
    commit = api(
        "POST",
        f"/repos/{repository}/git/commits",
        {"message": message, "tree": _sha(tree), "parents": [parent]},
    )
    api(
        "POST",
        f"/repos/{repository}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": _sha(commit)},
    )
    created = api(
        "POST",
        f"/repos/{repository}/pulls",
        {
            "title": title(title_prefix, refreshes),
            "head": branch,
            "base": base,
            "body": pr_body(refreshes),
        },
    )
    number = _field(created, "number")
    if not isinstance(number, int):
        raise ApiError(0, "the new pull request has no number")
    return number


def _field(document: object, key: str) -> object:
    if not isinstance(document, dict) or key not in document:
        raise ApiError(0, f"the answer has no `{key}`")
    return document[key]


def _sha(document: object) -> str:
    sha = _field(document, "sha")
    if not isinstance(sha, str):
        raise ApiError(0, "the answer's `sha` is not a string")
    return sha


def github_api(token: str) -> Api:
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)

    def call(method: str, path: str, payload: Mapping[str, object] | None) -> object:
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(  # noqa: S310 - a fixed https origin
            f"{GITHUB_API}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT_S) as response:
                body: bytes = response.read()
        except urllib.error.HTTPError as error:
            raise ApiError(error.code, error.read().decode(errors="replace")) from error
        return json.loads(body) if body else None

    return call


def write_plan(path: Path, report: Report) -> None:
    refreshes = [asdict(refresh) for refresh in report.refreshes]
    path.write_text(json.dumps({"refreshes": refreshes, "errors": report.errors}), encoding="utf-8")


def read_plan(path: Path) -> list[Refresh]:
    document = json.loads(path.read_text(encoding="utf-8"))
    return [
        Refresh(item["image"], tuple(item["old"]), item["new"], tuple(item["paths"]))
        for item in document["refreshes"]
    ]


def run_check(args: argparse.Namespace) -> None:
    paths = dockerfiles(args.root, args.pattern)
    report = check(paths, args.root, resolver_cache(registry_resolver()))
    write_plan(args.plan, report)
    if args.github_output is not None:
        changed = "true" if report.refreshes else "false"
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(f"changed={changed}\nerrors={len(report.errors)}\n")
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(summary(report))
    logger.info(
        "Checked %d pinned base images in %d files: %d moved, %d failed",
        report.pins,
        len(paths),
        len(report.refreshes),
        len(report.errors),
    )


def run_publish(args: argparse.Namespace) -> None:
    token = os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("publish needs GH_TOKEN")
    number = publish(
        read_plan(args.plan),
        args.root,
        github_api(token),
        repository=args.repository,
        branch=args.branch,
        base=args.base,
        parent=args.parent,
        title_prefix=args.title_prefix,
    )
    logger.info("Opened pull request #%d", number)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="Move each moved pin and write a plan")
    check_parser.add_argument(
        "--pattern", action="append", required=True, help="A git pathspec naming Dockerfiles"
    )
    check_parser.add_argument("--plan", required=True, type=Path, help="Where to write the plan")
    check_parser.add_argument("--github-output", type=Path, help="Append step outputs here")
    check_parser.add_argument("--summary", type=Path, help="Append a Markdown summary here")
    publish_parser = commands.add_parser("publish", help="Commit the plan's files to the PR")
    publish_parser.add_argument("--plan", required=True, type=Path)
    publish_parser.add_argument("--repository", required=True, help="owner/repo")
    publish_parser.add_argument("--branch", required=True, help="A branch that does not exist yet")
    publish_parser.add_argument("--base", required=True, help="The pull request's base branch")
    publish_parser.add_argument("--parent", required=True, help="The commit that was checked out")
    publish_parser.add_argument("--title-prefix", required=True)
    for sub in (check_parser, publish_parser):
        sub.add_argument("--root", default=Path(), type=Path, help="The caller's checkout")
    return parser.parse_args(argv)


COMMANDS: Mapping[str, Callable[[argparse.Namespace], None]] = {
    "check": run_check,
    "publish": run_publish,
}


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    args = parse_args(argv)
    COMMANDS[args.command](args)


if __name__ == "__main__":
    main()
