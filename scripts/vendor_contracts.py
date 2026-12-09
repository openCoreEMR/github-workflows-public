#!/usr/bin/env python3
"""Re-cut each vendor contract a repository pins, and say which ones changed upstream.

vendor-contracts.yml runs this on a schedule in each repository that calls a
vendor directly. The repository lists its contracts in a manifest; each one
names a pinned file, the upstream source it was cut from, and how to cut it:

    (no extract)  The pinned file is a byte-for-byte copy of the source.
    <path>.jq     The pinned file is the jq filter's output over the source.
    sha256        The pinned file holds the source's SHA-256, for sources
                  nobody can pin a copy of (a script loaded at run time).

A jq filter prints one JSON object. It gets `$source` (a permalink to what it
read) and `$fetched` (the UTC date), and for each extra input `<key>` a
`--slurpfile <key>` and `$<key>Source`. Those values change on every run, so
as top-level keys of the object they never count as a change: a contract
changes only when the rest of its output does. A contract that did not change
keeps its file untouched, so its recorded commit stays the one the repository
last reviewed.

`check` rewrites the changed files and writes a plan. `publish` commits them
through the GitHub API to one pull request branch: on top of the open pull
request's branch when there is one, so commits pushed there stay, and the
repository's own tests decide whether the change breaks anything.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

GITHUB_API = "https://api.github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"
USER_AGENT = "openCoreEMR-vendor-contracts"
FETCH_TIMEOUT_S = 60
JQ_TIMEOUT_S = 120
# Real OpenAPI specs run to a few MB; refuse anything far past that.
MAX_SOURCE_BYTES = 64 * 1024 * 1024
SHA256 = "sha256"
INJECTED_KEYS = frozenset({"source", "fetched"})
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
INPUT_KEY_RE = re.compile(r"^[a-z][A-Za-z0-9]*$")
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
API_TIMEOUT_S = 30
REGULAR_FILE_MODE = "100644"

logger = logging.getLogger("vendor_contracts")

Fetcher = Callable[[str], bytes]
HeadResolver = Callable[[str], str]
# (method, path, payload) -> the decoded JSON answer, or None when it has no body.
Api = Callable[[str, str, Mapping[str, object] | None], object]


class ManifestError(ValueError):
    """The manifest does not describe a contract this script can check."""


class FetchError(RuntimeError):
    """An upstream source could not be read."""


class ExtractError(ValueError):
    """A jq filter did not produce exactly one JSON document."""


class PublishError(RuntimeError):
    """The pull request branch changed during the run, so publishing would overwrite it."""


class ApiError(RuntimeError):
    """The GitHub API refused a call."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect off https, which would let a network attacker supply the contract."""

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
            raise FetchError(f"{req.full_url} redirected off https to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceSpec:
    """Where a contract's upstream lives: a file in a GitHub repository, or a URL."""

    github: str | None = None
    path: str | None = None
    url: str | None = None


@dataclass(frozen=True, slots=True)
class Source:
    """A source resolved for one run: where to read it, and what to record."""

    url: str
    permalink: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Contract:
    name: str
    pinned: Path
    source: SourceSpec
    extract: str | None
    inputs: tuple[tuple[str, SourceSpec], ...] = ()

    def injected_keys(self) -> frozenset[str]:
        return INJECTED_KEYS | {f"{key}Source" for key, _ in self.inputs}


@dataclass(frozen=True, slots=True)
class Change:
    name: str
    pinned: Path
    permalink: str


@dataclass(slots=True)
class Report:
    changes: list[Change] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def _require_str(entry: Mapping[str, object], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or value == "":
        raise ManifestError(f"{where}: `{key}` must be a non-empty string")
    return value


def _relative_path(value: str, where: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ManifestError(f"{where}: `{value}` must be a path inside the repository")
    return path


def parse_source(value: object, where: str) -> SourceSpec:
    keys = frozenset(value) if isinstance(value, dict) else frozenset()
    match value:
        case {"github": str(repo), "path": str(path)} if keys == {"github", "path"}:
            if GITHUB_REPO_RE.match(repo) is None:
                raise ManifestError(f"{where}: `{repo}` is not an owner/repo")
            _relative_path(path, where)
            return SourceSpec(github=repo, path=path)
        case {"url": str(url)} if keys == {"url"}:
            if urllib.parse.urlsplit(url).scheme != "https":
                raise ManifestError(f"{where}: `{url}` must be an https URL")
            return SourceSpec(url=url)
        case _:
            raise ManifestError(f"{where}: a source is {{github, path}} or {{url}}")


def parse_inputs(value: object, where: str) -> tuple[tuple[str, SourceSpec], ...]:
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ManifestError(f"{where}: `inputs` must map names to sources")
    inputs: list[tuple[str, SourceSpec]] = []
    for key, spec in sorted(value.items()):
        if not isinstance(key, str) or INPUT_KEY_RE.match(key) is None or key in INJECTED_KEYS:
            raise ManifestError(
                f"{where}: input `{key}` must be a jq name other than source/fetched"
            )
        inputs.append((key, parse_source(spec, f"{where} input {key}")))
    # Each input also binds $<key>Source; jq keeps the first of two equal names.
    generated = {f"{key}Source" for key, _ in inputs}
    if clash := sorted(generated & {key for key, _ in inputs}):
        raise ManifestError(f"{where}: input names {clash} collide with $<input>Source")
    return tuple(inputs)


def parse_contract(entry: object, index: int) -> Contract:
    where = f"contracts[{index}]"
    if not isinstance(entry, dict):
        raise ManifestError(f"{where}: must be a mapping")
    name = _require_str(entry, "name", where)
    if NAME_RE.match(name) is None:
        raise ManifestError(f"{where}: name `{name}` must be lowercase words joined by hyphens")
    extract = entry.get("extract")
    if extract is not None and not isinstance(extract, str):
        raise ManifestError(f"{name}: `extract` must be a .jq path or `sha256`")
    if isinstance(extract, str) and extract != SHA256:
        if not extract.endswith(".jq"):
            raise ManifestError(f"{name}: `extract` must be a .jq path or `sha256`")
        _relative_path(extract, name)
    inputs = parse_inputs(entry.get("inputs"), name)
    if inputs and (extract is None or extract == SHA256):
        raise ManifestError(f"{name}: `inputs` need a jq extract")
    return Contract(
        name=name,
        pinned=_relative_path(_require_str(entry, "pinned", name), name),
        source=parse_source(entry.get("source"), name),
        extract=extract,
        inputs=inputs,
    )


def parse_manifest(document: object) -> tuple[Contract, ...]:
    if not isinstance(document, dict) or not isinstance(document.get("contracts"), list):
        raise ManifestError("the manifest must have a `contracts` list")
    contracts = tuple(parse_contract(entry, i) for i, entry in enumerate(document["contracts"]))
    if not contracts:
        raise ManifestError("the manifest lists no contracts")
    names = [contract.name for contract in contracts]
    pinned = [contract.pinned for contract in contracts]
    if len(set(names)) != len(names) or len(set(pinned)) != len(pinned):
        raise ManifestError("contract names and pinned files must be unique")
    return contracts


def resolve(spec: SourceSpec, heads: HeadResolver) -> Source:
    if spec.github is not None and spec.path is not None:
        sha = heads(spec.github)
        path = urllib.parse.quote(spec.path, safe="/")
        return Source(
            url=f"{GITHUB_RAW}/{spec.github}/{sha}/{path}",
            permalink=f"https://github.com/{spec.github}/blob/{sha}/{path}",
        )
    if spec.url is not None:
        return Source(url=spec.url, permalink=spec.url)
    raise ManifestError("a source has neither github nor url")


def run_jq(
    filter_path: Path,
    source_file: Path,
    source: Source,
    inputs: Sequence[tuple[str, Path, Source]],
    today: str,
) -> bytes:
    arguments = ["jq", "--arg", "source", source.permalink, "--arg", "fetched", today]
    for key, path, input_source in inputs:
        arguments += [
            "--slurpfile",
            key,
            str(path),
            "--arg",
            f"{key}Source",
            input_source.permalink,
        ]
    arguments += ["-f", str(filter_path), str(source_file)]
    # The filter and arguments come from the calling repository's own manifest.
    result = subprocess.run(arguments, capture_output=True, check=True, timeout=JQ_TIMEOUT_S)  # noqa: S603
    return result.stdout


def recut(
    contract: Contract, root: Path, fetch: Fetcher, heads: HeadResolver, today: str
) -> tuple[bytes, Source]:
    """Cut the contract fresh from upstream, without touching the pinned file."""
    source = resolve(contract.source, heads)
    body = fetch(source.url)
    if contract.extract is None:
        return body, source
    if contract.extract == SHA256:
        return f"{hashlib.sha256(body).hexdigest()}\n".encode(), source
    with tempfile.TemporaryDirectory() as scratch:
        scratch_dir = Path(scratch)
        source_file = scratch_dir / "source"
        source_file.write_bytes(body)
        inputs: list[tuple[str, Path, Source]] = []
        for key, spec in contract.inputs:
            input_source = resolve(spec, heads)
            input_file = scratch_dir / f"input-{key}"
            input_file.write_bytes(fetch(input_source.url))
            inputs.append((key, input_file, input_source))
        output = run_jq(root / contract.extract, source_file, source, inputs, today)
    try:
        document = json.loads(output)
    except json.JSONDecodeError as error:
        raise ExtractError(f"{contract.extract} must print one JSON document: {error}") from error
    # Provenance is ignored only as top-level keys, so anything else would change every run.
    if not isinstance(document, dict):
        raise ExtractError(f"{contract.extract} must print a JSON object")
    return output, source


def _canonical(document: object, keys: frozenset[str]) -> str:
    """Serialize without the injected keys, so true and 1 differ but key order does not."""
    if isinstance(document, dict):
        document = {key: value for key, value in document.items() if key not in keys}
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def has_changed(contract: Contract, old: bytes | None, new: bytes) -> bool:
    if old is None:
        return True
    if contract.extract is None or contract.extract == SHA256:
        return old != new
    try:
        old_document = json.loads(old)
    except json.JSONDecodeError:
        return True
    keys = contract.injected_keys()
    return _canonical(old_document, keys) != _canonical(json.loads(new), keys)


def pinned_path(root: Path, contract: Contract) -> Path:
    """Refuse a symlink anywhere in the path: the commit would name the link, not its target."""
    path = root.resolve() / contract.pinned
    if path.resolve() != path:
        raise ManifestError(f"{contract.name}: `{contract.pinned}` goes through a symlink")
    return path


def check(
    contracts: Sequence[Contract], root: Path, fetch: Fetcher, heads: HeadResolver, today: str
) -> Report:
    """Rewrite every pinned file whose contract changed upstream, and report each outcome."""
    report = Report()
    for contract in contracts:
        try:
            change = check_one(contract, root, fetch, heads, today)
        except (FetchError, ValueError, OSError, subprocess.SubprocessError) as error:
            detail = (
                error.stderr.decode(errors="replace")
                if isinstance(error, subprocess.CalledProcessError)
                else ""
            )
            report.errors.append((contract.name, f"{error} {detail}".strip()))
            logger.error("Could not re-cut a contract", extra={"contract": contract.name})
            continue
        if change is not None:
            report.changes.append(change)
    return report


def check_one(
    contract: Contract, root: Path, fetch: Fetcher, heads: HeadResolver, today: str
) -> Change | None:
    path = pinned_path(root, contract)
    new, source = recut(contract, root, fetch, heads, today)
    old = path.read_bytes() if path.exists() else None
    if not has_changed(contract, old, new):
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(new)
    return Change(contract.name, contract.pinned, source.permalink)


def http_fetcher(token: str | None) -> Fetcher:
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)

    def fetch(url: str) -> bytes:
        if urllib.parse.urlsplit(url).scheme != "https":
            raise FetchError(f"refusing to fetch {url}: not https")
        headers = {"User-Agent": USER_AGENT}
        if url.startswith(f"{GITHUB_API}/"):
            # The sha media type answers a commit lookup with the bare SHA.
            headers["Accept"] = "application/vnd.github.sha"
            if token is not None:
                headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, headers=headers)  # noqa: S310 - https checked above
        try:
            with opener.open(request, timeout=FETCH_TIMEOUT_S) as response:
                body: bytes = response.read(MAX_SOURCE_BYTES + 1)
        except OSError as error:
            raise FetchError(f"{url}: {error}") from error
        if len(body) > MAX_SOURCE_BYTES:
            raise FetchError(f"{url}: larger than {MAX_SOURCE_BYTES} bytes")
        return body

    return fetch


def head_resolver(fetch: Fetcher) -> HeadResolver:
    """Resolve each repository's head once, so one run cuts all its files from one commit."""
    heads: dict[str, str] = {}

    def resolve_head(repo: str) -> str:
        if repo not in heads:
            sha = fetch(f"{GITHUB_API}/repos/{repo}/commits/HEAD").decode().strip()
            if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
                raise FetchError(f"{repo}: the head is not a commit SHA")
            heads[repo] = sha
        return heads[repo]

    return resolve_head


def summary(report: Report, total: int) -> str:
    lines = [
        f"Checked {total} vendor contracts: {len(report.changes)} changed,"
        f" {len(report.errors)} failed.",
        "",
    ]
    lines += [f"- changed `{change.name}`: {change.permalink}" for change in report.changes]
    lines += [f"- failed `{name}`: {detail}" for name, detail in report.errors]
    return "\n".join(lines) + "\n"


def change_list(changes: Sequence[Change]) -> str:
    return "\n".join(
        f"- `{change.name}`: `{change.pinned}` from {change.permalink}" for change in changes
    )


def pr_body(changes: Sequence[Change]) -> str:
    return "\n\n".join(
        [
            "Upstream changed vendor contracts this repository pins. The vendor-contracts"
            " workflow re-cut them from upstream; nobody edited them by hand.",
            "This repository's tests decide whether the change breaks anything. When they"
            " pass and the diff needs no code change, merge it. Otherwise push the fix to"
            " this branch: later runs add their commits on top of it.",
            change_list(changes),
        ]
    )


def title(prefix: str, changes: Sequence[Change]) -> str:
    return f"{prefix}: re-cut {', '.join(change.name for change in changes)} from upstream"


def _move_branch(
    api: Api, repository: str, branch: str, sha: str, expected_head: str | None
) -> None:
    """Point a branch with no open pull request at a fresh commit, creating it if missing.

    `expected_head` is the branch head the run saw before downloading, or None when
    the branch did not exist. A pull request opened, or a push made, since then
    refuses the reset rather than discarding that work.
    """
    owner = repository.split("/")[0]
    head = urllib.parse.quote(f"{owner}:{branch}", safe="")
    if api("GET", f"/repos/{repository}/pulls?state=open&head={head}", None):
        raise PublishError(f"a pull request from {branch} opened during the run")
    ref = f"/repos/{repository}/git/refs/heads/{branch}"
    try:
        current = api("GET", ref, None)
    except ApiError as error:
        if error.status != 404 or expected_head is not None:
            raise
        api("POST", f"/repos/{repository}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        return
    if _sha(_field(current, "object")) != expected_head:
        raise PublishError(f"{branch} moved during the run")
    api("PATCH", ref, {"sha": sha, "force": True})


def publish(
    changes: Sequence[Change],
    root: Path,
    api: Api,
    *,
    repository: str,
    branch: str,
    base: str,
    parent: str,
    pr: int | None,
    title_prefix: str,
    reviewers: Sequence[str] = (),
    branch_head: str | None = None,
) -> int:
    """Commit the changed files onto `parent` and point the pull request at it.

    With an open pull request, `parent` is its branch head and the ref moves only
    forward, so a push made since the checkout fails this step instead of being lost.
    """
    if not changes:
        raise ValueError("nothing to publish")
    entries = []
    for change in changes:
        content = base64.b64encode((root / change.pinned).read_bytes()).decode()
        blob = api(
            "POST", f"/repos/{repository}/git/blobs", {"content": content, "encoding": "base64"}
        )
        entries.append(
            {
                "path": str(change.pinned),
                "mode": REGULAR_FILE_MODE,
                "type": "blob",
                "sha": _sha(blob),
            }
        )
    parent_commit = api("GET", f"/repos/{repository}/git/commits/{parent}", None)
    tree_sha = _sha(_field(parent_commit, "tree"))
    tree = api("POST", f"/repos/{repository}/git/trees", {"base_tree": tree_sha, "tree": entries})
    message = f"{title(title_prefix, changes)}\n\n{change_list(changes)}\n"
    commit = api(
        "POST",
        f"/repos/{repository}/git/commits",
        {"message": message, "tree": _sha(tree), "parents": [parent]},
    )
    if pr is not None:
        api(
            "PATCH",
            f"/repos/{repository}/git/refs/heads/{branch}",
            {"sha": _sha(commit), "force": False},
        )
        comment = f"A later run re-cut more contracts:\n\n{change_list(changes)}"
        api("POST", f"/repos/{repository}/issues/{pr}/comments", {"body": comment})
        return pr
    _move_branch(api, repository, branch, _sha(commit), branch_head)
    created = api(
        "POST",
        f"/repos/{repository}/pulls",
        {
            "title": title(title_prefix, changes),
            "head": branch,
            "base": base,
            "body": pr_body(changes),
        },
    )
    number = _field(created, "number")
    if not isinstance(number, int):
        raise ApiError(0, "the new pull request has no number")
    if reviewers:
        api(
            "POST",
            f"/repos/{repository}/pulls/{number}/requested_reviewers",
            {"reviewers": list(reviewers)},
        )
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
            with opener.open(request, timeout=API_TIMEOUT_S) as response:
                body: bytes = response.read()
        except urllib.error.HTTPError as error:
            raise ApiError(error.code, error.read().decode(errors="replace")) from error
        return json.loads(body) if body else None

    return call


def write_plan(path: Path, report: Report) -> None:
    changes = [{**asdict(change), "pinned": str(change.pinned)} for change in report.changes]
    path.write_text(json.dumps({"changes": changes, "errors": report.errors}), encoding="utf-8")


def read_plan(path: Path) -> list[Change]:
    document = json.loads(path.read_text(encoding="utf-8"))
    return [
        Change(change["name"], Path(change["pinned"]), change["permalink"])
        for change in document["changes"]
    ]


def run_check(args: argparse.Namespace) -> None:
    contracts = parse_manifest(json.loads(args.manifest.read_text(encoding="utf-8")))
    fetch = http_fetcher(os.environ.get("GH_TOKEN") or None)
    report = check(contracts, args.root, fetch, head_resolver(fetch), args.today)
    write_plan(args.plan, report)
    if args.github_output is not None:
        changed = "true" if report.changes else "false"
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(f"changed={changed}\nerrors={len(report.errors)}\n")
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(summary(report, len(contracts)))
    logger.info(
        "Checked vendor contracts",
        extra={
            "total": len(contracts),
            "changed": len(report.changes),
            "failed": len(report.errors),
        },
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
        pr=args.pr,
        title_prefix=args.title_prefix,
        reviewers=tuple(name for name in args.reviewers.split(",") if name.strip()),
        branch_head=args.branch_head or None,
    )
    logger.info("Published vendor contracts", extra={"pull_request": number})


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="Re-cut every contract and write a plan")
    check_parser.add_argument("--manifest", required=True, type=Path, help="The manifest as JSON")
    check_parser.add_argument("--plan", required=True, type=Path, help="Where to write the plan")
    check_parser.add_argument("--today", default=datetime.now(UTC).date().isoformat())
    check_parser.add_argument("--github-output", type=Path, help="Append step outputs here")
    check_parser.add_argument("--summary", type=Path, help="Append a Markdown summary here")
    publish_parser = commands.add_parser("publish", help="Commit the plan's files to the PR")
    publish_parser.add_argument("--plan", required=True, type=Path)
    publish_parser.add_argument("--repository", required=True, help="owner/repo")
    publish_parser.add_argument("--branch", required=True, help="The pull request branch")
    publish_parser.add_argument("--base", required=True, help="The pull request's base branch")
    publish_parser.add_argument("--parent", required=True, help="The commit that was checked out")
    publish_parser.add_argument("--pr", type=int, help="The open pull request, if any")
    publish_parser.add_argument(
        "--branch-head", default="", help="The branch head seen before downloading, if any"
    )
    publish_parser.add_argument("--title-prefix", required=True)
    publish_parser.add_argument("--reviewers", default="", help="Comma-separated logins")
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
