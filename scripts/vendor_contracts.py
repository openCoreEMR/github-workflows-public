#!/usr/bin/env python3
"""Re-cut each vendor contract a repository pins, and say which ones changed upstream.

vendor-contracts.yml runs this on a schedule in each repository that calls a
vendor directly. The repository lists its contracts in a manifest; each one
names a pinned file, the upstream source it was cut from, and how to cut it:

    (no extract)  The pinned file is a byte-for-byte copy of the source.
    <path>.jq     The pinned file is the jq filter's output over the source.
    sha256        The pinned file holds the source's SHA-256, for sources
                  nobody can pin a copy of (a script loaded at run time).

A jq filter gets `$source` (a permalink to what it read) and `$fetched` (the
UTC date), and for each extra input `<key>` a `--slurpfile <key>` and
`$<key>Source`. Those values change on every run, so they never count as a
change: a contract changes only when the rest of its output does. A contract
that did not change keeps its file untouched, so its recorded commit stays
the one the repository last reviewed.

The workflow turns the changed files into one pull request, and the
repository's own tests decide whether the change breaks anything.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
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
# Delimits the multi-line outputs in GITHUB_OUTPUT.
OUTPUT_DELIMITER = "VENDOR_CONTRACTS_EOF"

logger = logging.getLogger("vendor_contracts")

Fetcher = Callable[[str], bytes]
HeadResolver = Callable[[str], str]


class ManifestError(ValueError):
    """The manifest does not describe a contract this script can check."""


class FetchError(RuntimeError):
    """An upstream source could not be read."""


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
        return Source(
            url=f"{GITHUB_RAW}/{spec.github}/{sha}/{spec.path}",
            permalink=f"https://github.com/{spec.github}/blob/{sha}/{spec.path}",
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
    return output, source


def _without(document: object, keys: frozenset[str]) -> object:
    if isinstance(document, dict):
        return {key: value for key, value in document.items() if key not in keys}
    return document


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
    return _without(old_document, keys) != _without(json.loads(new), keys)


def pinned_path(root: Path, contract: Contract) -> Path:
    path = (root / contract.pinned).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ManifestError(f"{contract.name}: `{contract.pinned}` leaves the repository")
    return path


def check(
    contracts: Sequence[Contract], root: Path, fetch: Fetcher, heads: HeadResolver, today: str
) -> Report:
    """Rewrite every pinned file whose contract changed upstream, and report each outcome."""
    report = Report()
    for contract in contracts:
        try:
            path = pinned_path(root, contract)
            new, source = recut(contract, root, fetch, heads, today)
        except (FetchError, ManifestError, OSError, subprocess.SubprocessError) as error:
            detail = (
                error.stderr.decode(errors="replace")
                if isinstance(error, subprocess.CalledProcessError)
                else ""
            )
            report.errors.append((contract.name, f"{error} {detail}".strip()))
            logger.error("Could not re-cut a contract", extra={"contract": contract.name})
            continue
        old = path.read_bytes() if path.exists() else None
        if has_changed(contract, old, new):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(new)
            report.changes.append(Change(contract.name, contract.pinned, source.permalink))
    return report


def http_fetcher(token: str | None) -> Fetcher:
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
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as response:  # noqa: S310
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


def pr_body(report: Report) -> str:
    lines = [
        (
            "Upstream changed vendor contracts this repository pins. The vendor-contracts"
            " workflow re-cut them from upstream; nobody edited them by hand."
        ),
        "",
        (
            "This repository's tests decide whether the change breaks anything. When they"
            " pass and the diff needs no code change, merge it. Otherwise push the fix to"
            " this branch."
        ),
        "",
    ]
    lines += [
        f"- `{change.name}`: `{change.pinned}` from {change.permalink}" for change in report.changes
    ]
    return "\n".join(lines)


def summary(report: Report, total: int) -> str:
    lines = [
        f"Checked {total} vendor contracts: {len(report.changes)} changed,"
        f" {len(report.errors)} failed.",
        "",
    ]
    lines += [f"- changed `{change.name}`: {change.permalink}" for change in report.changes]
    lines += [f"- failed `{name}`: {detail}" for name, detail in report.errors]
    return "\n".join(lines) + "\n"


def outputs(report: Report) -> str:
    paths = "\n".join(str(change.pinned) for change in report.changes)
    names = ", ".join(change.name for change in report.changes)
    return "\n".join(
        [
            f"changed={'true' if report.changes else 'false'}",
            f"errors={len(report.errors)}",
            f"names={names}",
            f"paths<<{OUTPUT_DELIMITER}",
            paths,
            OUTPUT_DELIMITER,
            f"body<<{OUTPUT_DELIMITER}",
            pr_body(report),
            OUTPUT_DELIMITER,
            "",
        ]
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--manifest", required=True, type=Path, help="The manifest, converted to JSON"
    )
    parser.add_argument(
        "--root", default=Path(), type=Path, help="The calling repository's checkout"
    )
    parser.add_argument(
        "--today", default=datetime.now(UTC).date().isoformat(), help="UTC date for $fetched"
    )
    parser.add_argument("--github-output", type=Path, help="Append step outputs here")
    parser.add_argument("--summary", type=Path, help="Append a Markdown summary here")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    args = parse_args(argv)
    contracts = parse_manifest(json.loads(args.manifest.read_text(encoding="utf-8")))
    fetch = http_fetcher(os.environ.get("GH_TOKEN") or None)
    report = check(contracts, args.root, fetch, head_resolver(fetch), args.today)
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(outputs(report))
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


if __name__ == "__main__":
    main()
