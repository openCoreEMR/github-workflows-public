"""Tests for vendor_contracts.py.

Run with `python3 -m unittest discover -s scripts`. The jq tests use the real
jq, as the workflow does.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import tempfile
import unittest
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import vendor_contracts as vc

OLD_SHA = "a" * 40
NEW_SHA = "b" * 40
CLAIMS_PATHS = {"/claims": {"get": {"operationId": "ListClaims"}}}
SPEC = {"paths": CLAIMS_PATHS, "info": {"version": "1"}}
CORE = {"servers": [{"url": "https://core.example.com"}]}
FILTER = '{source: $source, fetched: $fetched, operationId: .paths["/claims"].get.operationId}\n'
MULTI_FILTER = (
    "{source: $source, coreSource: $coreSource, fetched: $fetched,"
    ' op: .paths["/claims"].get.operationId, core: $core[0].servers[0].url}\n'
)


def raw(repo: str, sha: str, path: str) -> str:
    return f"{vc.GITHUB_RAW}/{repo}/{sha}/{path}"


class FakeUpstream:
    """Serves fixed bodies by URL, and counts head lookups."""

    def __init__(self, bodies: dict[str, bytes], head: str = NEW_SHA) -> None:
        self.bodies = bodies
        self.head = head
        self.head_lookups = 0

    def fetch(self, url: str) -> bytes:
        if url not in self.bodies:
            raise vc.FetchError(f"{url}: 404")
        return self.bodies[url]

    def heads(self, repo: str) -> str:
        self.head_lookups += 1
        return self.head


def manifest(*entries: dict[str, object]) -> tuple[vc.Contract, ...]:
    return vc.parse_manifest({"contracts": list(entries)})


class ParseManifestTest(unittest.TestCase):
    def test_reads_each_kind_of_contract(self) -> None:
        contracts = manifest(
            {"name": "copy", "pinned": "a.wsdl", "source": {"url": "https://x.example/a?WSDL"}},
            {
                "name": "hash",
                "pinned": "b.sha256",
                "source": {"url": "https://x.example/b.js"},
                "extract": "sha256",
            },
            {
                "name": "cut",
                "pinned": "c.json",
                "source": {"github": "example-vendor/openapi", "path": "healthcare.json"},
                "extract": "c.jq",
                "inputs": {"core": {"github": "example-vendor/openapi", "path": "core.json"}},
            },
        )
        self.assertEqual([c.name for c in contracts], ["copy", "hash", "cut"])
        self.assertEqual(
            contracts[2].injected_keys(), frozenset({"source", "fetched", "coreSource"})
        )

    def test_rejects_what_it_cannot_check(self) -> None:
        good = {"name": "ok", "pinned": "a.json", "source": {"url": "https://x.example/a"}}
        cases = {
            "no contracts": {"contracts": []},
            "not a list": {"contracts": {}},
            "plain http": {"contracts": [{**good, "source": {"url": "http://x.example/a"}}]},
            "both source kinds": {
                "contracts": [
                    {**good, "source": {"url": "https://x.example", "github": "a/b", "path": "c"}}
                ]
            },
            "escaping pinned": {"contracts": [{**good, "pinned": "../secrets"}]},
            "absolute pinned": {"contracts": [{**good, "pinned": "/etc/passwd"}]},
            "escaping filter": {"contracts": [{**good, "extract": "../x.jq"}]},
            "unknown extract": {"contracts": [{**good, "extract": "xpath"}]},
            "inputs without jq": {
                "contracts": [
                    {**good, "extract": "sha256", "inputs": {"core": {"url": "https://x.example"}}}
                ]
            },
            "input named source": {
                "contracts": [
                    {**good, "extract": "a.jq", "inputs": {"source": {"url": "https://x.example"}}}
                ]
            },
            "bad repo": {
                "contracts": [{**good, "source": {"github": "no-slash", "path": "a.json"}}]
            },
            "bad name": {"contracts": [{**good, "name": "Has Spaces"}]},
            "duplicate name": {"contracts": [good, {**good, "pinned": "b.json"}]},
            "duplicate pinned": {"contracts": [good, {**good, "name": "other"}]},
        }
        for label, document in cases.items():
            with self.subTest(label), self.assertRaises(vc.ManifestError):
                vc.parse_manifest(document)


class CheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.root = Path(self.scratch.name)
        (self.root / "cut.jq").write_text(FILTER, encoding="utf-8")
        (self.root / "multi.jq").write_text(MULTI_FILTER, encoding="utf-8")

    def tearDown(self) -> None:
        self.scratch.cleanup()

    def jq_contract(self) -> tuple[vc.Contract, ...]:
        return manifest(
            {
                "name": "cut",
                "pinned": "pinned/cut.json",
                "source": {"github": "example-vendor/openapi", "path": "claims.json"},
                "extract": "cut.jq",
            }
        )

    def upstream(self, spec: object, head: str = NEW_SHA) -> FakeUpstream:
        return FakeUpstream(
            {raw("example-vendor/openapi", head, "claims.json"): json.dumps(spec).encode()}, head
        )

    def pin_from(self, head: str, fetched: str) -> bytes:
        """Cut the pinned file as an earlier run would have."""
        upstream = self.upstream(SPEC, head)
        vc.check(self.jq_contract(), self.root, upstream.fetch, upstream.heads, fetched)
        return (self.root / "pinned/cut.json").read_bytes()

    def test_first_cut_writes_the_file_with_its_provenance(self) -> None:
        report = vc.check(self.jq_contract(), self.root, *self._fake(SPEC), "2026-12-09")
        document = json.loads((self.root / "pinned/cut.json").read_text(encoding="utf-8"))
        self.assertEqual(
            document["source"],
            f"https://github.com/example-vendor/openapi/blob/{NEW_SHA}/claims.json",
        )
        self.assertEqual(document["fetched"], "2026-12-09")
        self.assertEqual([c.name for c in report.changes], ["cut"])

    def test_a_new_upstream_commit_alone_is_not_a_change(self) -> None:
        before = self.pin_from(OLD_SHA, "2026-11-01")
        report = vc.check(self.jq_contract(), self.root, *self._fake(SPEC), "2026-12-09")
        self.assertEqual(report.changes, [])
        self.assertEqual(report.errors, [])
        # The file keeps the commit the repository last reviewed.
        self.assertEqual((self.root / "pinned/cut.json").read_bytes(), before)

    def test_a_changed_extract_is_rewritten_from_the_new_commit(self) -> None:
        self.pin_from(OLD_SHA, "2026-11-01")
        changed = {"paths": {"/claims": {"get": {"operationId": "ListClaimsV2"}}}}
        report = vc.check(self.jq_contract(), self.root, *self._fake(changed), "2026-12-09")
        document = json.loads((self.root / "pinned/cut.json").read_text(encoding="utf-8"))
        self.assertEqual(document["operationId"], "ListClaimsV2")
        self.assertIn(NEW_SHA, document["source"])
        self.assertEqual(report.changes[0].permalink, document["source"])

    def test_a_change_outside_the_extract_is_not_a_change(self) -> None:
        self.pin_from(OLD_SHA, "2026-11-01")
        unrelated = {"info": {"version": "2"}, "paths": {**CLAIMS_PATHS, "/treasury": {}}}
        report = vc.check(self.jq_contract(), self.root, *self._fake(unrelated), "2026-12-09")
        self.assertEqual(report.changes, [])
        self.assertEqual(report.errors, [])

    def test_extra_inputs_are_slurped_with_their_own_provenance(self) -> None:
        contracts = manifest(
            {
                "name": "multi",
                "pinned": "multi.json",
                "source": {"github": "example-vendor/openapi", "path": "claims.json"},
                "extract": "multi.jq",
                "inputs": {"core": {"github": "example-vendor/openapi", "path": "core.json"}},
            }
        )
        upstream = FakeUpstream(
            {
                raw("example-vendor/openapi", NEW_SHA, "claims.json"): json.dumps(SPEC).encode(),
                raw("example-vendor/openapi", NEW_SHA, "core.json"): json.dumps(CORE).encode(),
            }
        )
        vc.check(contracts, self.root, upstream.fetch, upstream.heads, "2026-12-09")
        document = json.loads((self.root / "multi.json").read_text(encoding="utf-8"))
        self.assertEqual(document["core"], "https://core.example.com")
        self.assertTrue(document["coreSource"].endswith(f"{NEW_SHA}/core.json"))

    def test_a_copy_changes_on_any_byte(self) -> None:
        contracts = manifest(
            {"name": "wsdl", "pinned": "a.wsdl", "source": {"url": "https://x.example/a?WSDL"}}
        )
        (self.root / "a.wsdl").write_bytes(b"<old/>")
        upstream = FakeUpstream({"https://x.example/a?WSDL": b"<new/>"})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "2026-12-09")
        self.assertEqual((self.root / "a.wsdl").read_bytes(), b"<new/>")
        self.assertEqual(report.changes[0].permalink, "https://x.example/a?WSDL")
        self.assertEqual(upstream.head_lookups, 0)

    def test_a_hash_records_the_digest_not_the_body(self) -> None:
        contracts = manifest(
            {
                "name": "js",
                "pinned": "m.sha256",
                "source": {"url": "https://x.example/m.js"},
                "extract": "sha256",
            }
        )
        body = b"console.log(1)"
        digest = f"{hashlib.sha256(body).hexdigest()}\n"
        (self.root / "m.sha256").write_text(digest, encoding="utf-8")
        upstream = FakeUpstream({"https://x.example/m.js": body})
        self.assertEqual(
            vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x").changes, []
        )
        upstream.bodies["https://x.example/m.js"] = b"console.log(2)"
        self.assertEqual(
            len(vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x").changes), 1
        )
        self.assertNotIn(b"console", (self.root / "m.sha256").read_bytes())

    def test_one_failure_does_not_stop_the_others(self) -> None:
        contracts = manifest(
            {"name": "gone", "pinned": "gone.wsdl", "source": {"url": "https://x.example/gone"}},
            {"name": "here", "pinned": "here.wsdl", "source": {"url": "https://x.example/here"}},
        )
        (self.root / "gone.wsdl").write_bytes(b"kept")
        upstream = FakeUpstream({"https://x.example/here": b"new"})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual([name for name, _ in report.errors], ["gone"])
        self.assertEqual([c.name for c in report.changes], ["here"])
        self.assertEqual((self.root / "gone.wsdl").read_bytes(), b"kept")

    def test_a_failing_filter_is_reported_with_jq_stderr(self) -> None:
        (self.root / "broken.jq").write_text("{ not jq", encoding="utf-8")
        contracts = manifest(
            {
                "name": "broken",
                "pinned": "broken.json",
                "source": {"github": "example-vendor/openapi", "path": "claims.json"},
                "extract": "broken.jq",
            }
        )
        report = vc.check(contracts, self.root, *self._fake(SPEC), "x")
        self.assertEqual(report.errors[0][0], "broken")
        self.assertIn("syntax error", report.errors[0][1])
        self.assertFalse((self.root / "broken.json").exists())

    def test_a_symlink_out_of_the_repository_is_refused(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (self.root / "link").symlink_to(outside.name)
        contracts = manifest(
            {"name": "out", "pinned": "link/x", "source": {"url": "https://x.example/a"}}
        )
        upstream = FakeUpstream({"https://x.example/a": b"body"})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual(report.errors[0][0], "out")
        self.assertFalse((Path(outside.name) / "x").exists())

    def _fake(self, spec: object) -> tuple[vc.Fetcher, vc.HeadResolver]:
        upstream = self.upstream(spec)
        return upstream.fetch, upstream.heads


class HeadResolverTest(unittest.TestCase):
    def test_resolves_each_repository_once(self) -> None:
        calls: list[str] = []

        def fetch(url: str) -> bytes:
            calls.append(url)
            return f"{NEW_SHA}\n".encode()

        heads = vc.head_resolver(fetch)
        self.assertEqual(heads("example-vendor/openapi"), NEW_SHA)
        self.assertEqual(heads("example-vendor/openapi"), NEW_SHA)
        self.assertEqual(calls, [f"{vc.GITHUB_API}/repos/example-vendor/openapi/commits/HEAD"])

    def test_refuses_anything_but_a_sha(self) -> None:
        heads = vc.head_resolver(lambda url: b'{"message": "Not Found"}')
        with self.assertRaises(vc.FetchError):
            heads("example-vendor/openapi")


class FindingsTest(unittest.TestCase):
    """Each case is a defect a review found in the first version."""

    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.root = Path(self.scratch.name)

    def tearDown(self) -> None:
        self.scratch.cleanup()

    def test_a_redirect_off_https_is_refused(self) -> None:
        handler = vc._HttpsOnlyRedirects()
        request = urllib.request.Request("https://x.example/spec.json")
        with self.assertRaises(vc.FetchError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://x.example/spec.json")

    def test_a_symlinked_pin_is_refused(self) -> None:
        (self.root / "data").mkdir()
        (self.root / "data/contract.json").write_bytes(b"old")
        (self.root / "alias.json").symlink_to("data/contract.json")
        contracts = manifest(
            {"name": "alias", "pinned": "alias.json", "source": {"url": "https://x.example/a"}}
        )
        upstream = FakeUpstream({"https://x.example/a": b"new"})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual([name for name, _ in report.errors], ["alias"])
        self.assertEqual((self.root / "data/contract.json").read_bytes(), b"old")

    def test_a_filter_with_no_output_fails_only_its_own_contract(self) -> None:
        (self.root / "empty.jq").write_text("empty", encoding="utf-8")
        (self.root / "empty.json").write_text('{"a": 1}', encoding="utf-8")
        contracts = manifest(
            {
                "name": "empty",
                "pinned": "empty.json",
                "source": {"url": "https://x.example/spec"},
                "extract": "empty.jq",
            },
            {"name": "copy", "pinned": "copy.wsdl", "source": {"url": "https://x.example/w"}},
        )
        upstream = FakeUpstream({"https://x.example/spec": b"{}", "https://x.example/w": b"<w/>"})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual([name for name, _ in report.errors], ["empty"])
        self.assertEqual([change.name for change in report.changes], ["copy"])

    def test_a_filter_must_print_an_object(self) -> None:
        (self.root / "list.jq").write_text("[{source: $source, op: .op}]", encoding="utf-8")
        contracts = manifest(
            {
                "name": "list",
                "pinned": "list.json",
                "source": {"url": "https://x.example/spec"},
                "extract": "list.jq",
            }
        )
        upstream = FakeUpstream({"https://x.example/spec": b'{"op": "a"}'})
        report = vc.check(contracts, self.root, upstream.fetch, upstream.heads, "x")
        self.assertIn("must print a JSON object", report.errors[0][1])
        self.assertFalse((self.root / "list.json").exists())

    def test_a_github_path_is_url_encoded(self) -> None:
        spec = vc.SourceSpec(github="example-vendor/openapi", path="specs/Claims API#v2.json")
        source = vc.resolve(spec, lambda repo: NEW_SHA)
        self.assertTrue(source.url.endswith("/specs/Claims%20API%23v2.json"))
        self.assertTrue(source.permalink.endswith("/specs/Claims%20API%23v2.json"))

    def test_true_and_one_are_different_contracts(self) -> None:
        contract = manifest(
            {
                "name": "cut",
                "pinned": "c.json",
                "source": {"url": "https://x.example/a"},
                "extract": "c.jq",
            }
        )[0]
        self.assertTrue(vc.has_changed(contract, b'{"enum": [true]}', b'{"enum": [1]}'))
        self.assertFalse(
            vc.has_changed(contract, b'{"a": 1, "b": 2, "fetched": "x"}', b'{"b":2,"a":1}')
        )

    def test_an_input_named_like_another_inputs_source_is_refused(self) -> None:
        url = {"url": "https://x.example/a"}
        with self.assertRaises(vc.ManifestError):
            manifest(
                {
                    "name": "clash",
                    "pinned": "c.json",
                    "source": url,
                    "extract": "c.jq",
                    "inputs": {"core": url, "coreSource": url},
                }
            )


class FakeApi:
    """Records each call and answers like the GitHub API."""

    def __init__(self, branch_exists: bool = False) -> None:
        self.calls: list[tuple[str, str, object]] = []
        self.branch_exists = branch_exists

    def __call__(self, method: str, path: str, payload: object) -> object:
        self.calls.append((method, path, payload))
        if method == "POST" and path.endswith("/git/refs") and self.branch_exists:
            raise vc.ApiError(422, "Reference already exists")
        if method == "GET" and "/git/commits/" in path:
            return {"tree": {"sha": "tree-of-parent"}}
        if method == "POST" and path.endswith("/pulls"):
            return {"number": 7}
        return {"sha": f"sha-{len(self.calls)}"}

    def paths(self, method: str) -> list[str]:
        return [path for verb, path, _ in self.calls if verb == method]

    def payload(self, method: str, suffix: str) -> Any:
        return next(
            body for verb, path, body in self.calls if verb == method and path.endswith(suffix)
        )


class PublishTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.root = Path(self.scratch.name)
        (self.root / "pinned").mkdir()
        (self.root / "pinned/cut.json").write_bytes(b'{"a": 1}')
        self.changes = [vc.Change("cut", Path("pinned/cut.json"), "https://x.example/a")]

    def tearDown(self) -> None:
        self.scratch.cleanup()

    def run_publish(self, api: FakeApi) -> int:
        return vc.publish(
            self.changes,
            self.root,
            api,
            repository="o/r",
            branch="vendor-contracts/upstream-42",
            base="main",
            parent=OLD_SHA,
            title_prefix="chore(vendor-contracts)",
        )

    def test_opens_a_pull_request_from_a_new_branch_on_the_checked_out_commit(self) -> None:
        api = FakeApi()
        self.assertEqual(self.run_publish(api), 7)
        self.assertEqual(api.payload("POST", "/git/commits")["parents"], [OLD_SHA])
        self.assertEqual(api.payload("POST", "/git/trees")["base_tree"], "tree-of-parent")
        ref = api.payload("POST", "/git/refs")
        self.assertEqual(ref, {"ref": "refs/heads/vendor-contracts/upstream-42", "sha": "sha-4"})
        pull = api.payload("POST", "/pulls")
        self.assertEqual((pull["head"], pull["base"]), ("vendor-contracts/upstream-42", "main"))
        self.assertIn("pinned/cut.json", pull["body"])
        # Nothing ever moves an existing branch.
        self.assertEqual(api.paths("PATCH"), [])

    def test_an_existing_branch_stops_it_before_the_pull_request(self) -> None:
        api = FakeApi(branch_exists=True)
        with self.assertRaises(vc.ApiError):
            self.run_publish(api)
        self.assertNotIn("/repos/o/r/pulls", api.paths("POST"))
        self.assertEqual(api.paths("PATCH"), [])

    def test_the_blob_carries_the_rewritten_file(self) -> None:
        api = FakeApi()
        self.run_publish(api)
        blob = api.payload("POST", "/git/blobs")
        self.assertEqual(base64.b64decode(blob["content"]), b'{"a": 1}')

    def test_an_executable_pin_stays_executable(self) -> None:
        (self.root / "pinned/cut.json").chmod(0o755)
        api = FakeApi()
        self.run_publish(api)
        self.assertEqual(api.payload("POST", "/git/trees")["tree"][0]["mode"], "100755")

    def test_a_title_too_long_for_github_falls_back_to_a_count(self) -> None:
        self.changes = [
            vc.Change(
                f"example-vendor-contract-{n:02}", Path("pinned/cut.json"), "https://x.example/a"
            )
            for n in range(12)
        ]
        api = FakeApi()
        self.run_publish(api)
        pull = api.payload("POST", "/pulls")
        self.assertLessEqual(len(pull["title"]), vc.MAX_TITLE_CHARS)
        self.assertEqual(
            pull["title"], "chore(vendor-contracts): re-cut 12 vendor contracts from upstream"
        )
        # The body still names every one.
        self.assertIn("example-vendor-contract-11", pull["body"])

    def test_a_short_title_names_the_contracts(self) -> None:
        self.assertEqual(
            vc.title("chore(vendor-contracts)", self.changes),
            "chore(vendor-contracts): re-cut cut from upstream",
        )

    def test_the_plan_round_trips(self) -> None:
        plan = self.root / "plan.json"
        vc.write_plan(plan, vc.Report(changes=list(self.changes), errors=[("gone", "404")]))
        self.assertEqual(vc.read_plan(plan), self.changes)


class RoundThreeTest(unittest.TestCase):
    """Defects the third review found."""

    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.root = Path(self.scratch.name)

    def tearDown(self) -> None:
        self.scratch.cleanup()

    def jq_contract(self, name: str = "cut") -> tuple[vc.Contract, ...]:
        return manifest(
            {
                "name": name,
                "pinned": f"{name}.json",
                "source": {"url": "https://x.example/spec"},
                "extract": f"{name}.jq",
            }
        )

    def test_a_filter_cannot_read_the_job_environment(self) -> None:
        (self.root / "env.jq").write_text("{leak: $ENV.VENDOR_CONTRACTS_TEST_SECRET}")
        upstream = FakeUpstream({"https://x.example/spec": b"{}"})
        with mock.patch.dict(os.environ, {"VENDOR_CONTRACTS_TEST_SECRET": "s3cret"}):
            vc.check(self.jq_contract("env"), self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual(json.loads((self.root / "env.json").read_text()), {"leak": None})

    def test_pins_in_reserved_directories_are_refused(self) -> None:
        for pinned in (".vendor-contracts-src/scripts/vendor_contracts.py", ".git/config"):
            with self.subTest(pinned), self.assertRaises(vc.ManifestError):
                manifest({"name": "x", "pinned": pinned, "source": {"url": "https://x.example"}})

    def test_a_redirect_to_another_host_drops_the_token(self) -> None:
        handler = vc._HttpsOnlyRedirects()
        request = urllib.request.Request(  # noqa: S310 - a fixed https URL, never opened
            f"{vc.GITHUB_API}/repos/o/r/tarball/main", headers={"Authorization": "Bearer t"}
        )
        moved = handler.redirect_request(
            request, None, 302, "Found", {}, "https://codeload.example/x"
        )
        self.assertIsNotNone(moved)
        self.assertFalse(moved.has_header("Authorization"))  # type: ignore[union-attr]
        same = handler.redirect_request(request, None, 302, "Found", {}, f"{vc.GITHUB_API}/other")
        self.assertTrue(same.has_header("Authorization"))  # type: ignore[union-attr]

    def test_an_undecodable_old_pin_is_replaced(self) -> None:
        (self.root / "cut.jq").write_text("{op: .op}")
        (self.root / "cut.json").write_bytes(b"\x80\x81 not utf-8")
        upstream = FakeUpstream({"https://x.example/spec": b'{"op": "a"}'})
        report = vc.check(self.jq_contract(), self.root, upstream.fetch, upstream.heads, "x")
        self.assertEqual((report.errors, len(report.changes)), ([], 1))

    def test_decimals_compare_as_written(self) -> None:
        contract = self.jq_contract()[0]
        self.assertTrue(
            vc.has_changed(contract, b'{"n": 1.00000000000000001}', b'{"n": 1.00000000000000002}')
        )
        self.assertFalse(vc.has_changed(contract, b'{"n": 1.5}', b'{"n": 1.5}'))
        # A number never equals an object that spells out a number.
        self.assertTrue(vc.has_changed(contract, b'{"n": {"$decimal": "1.5"}}', b'{"n": 1.5}'))
        self.assertTrue(vc.has_changed(contract, b'{"n": "1.5"}', b'{"n": 1.5}'))
        self.assertTrue(vc.has_changed(contract, b'{"n": 1}', b'{"n": 1.0}'))

    def test_one_head_per_repository_whatever_its_case(self) -> None:
        calls: list[str] = []

        def fetch(url: str) -> bytes:
            calls.append(url)
            return f"{NEW_SHA}\n".encode()

        heads = vc.head_resolver(fetch)
        heads("Example-Vendor/OpenAPI")
        heads("example-vendor/openapi")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()


def reader(body: bytes, error: Exception | None = None) -> Callable[[int], bytes]:
    def read(amount: int) -> bytes:
        if error is not None:
            raise error
        return body[:amount]

    return read


class ReadBodyTest(unittest.TestCase):
    URL = "https://x.example/a"

    def test_a_complete_body_is_returned(self) -> None:
        self.assertEqual(vc.read_body(reader(b"abc"), "3", self.URL), b"abc")

    def test_a_body_without_a_length_is_returned(self) -> None:
        self.assertEqual(vc.read_body(reader(b"abc"), None, self.URL), b"abc")

    def test_a_body_shorter_than_its_length_is_refused(self) -> None:
        with self.assertRaisesRegex(vc.FetchError, "20 of 100"):
            vc.read_body(reader(b"x" * 20), "100", self.URL)

    def test_a_connection_closed_mid_body_is_a_fetch_error(self) -> None:
        broken = reader(b"", http.client.IncompleteRead(b"partial"))
        with self.assertRaises(vc.FetchError):
            vc.read_body(broken, None, self.URL)
