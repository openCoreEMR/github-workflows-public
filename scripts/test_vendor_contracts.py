"""Tests for vendor_contracts.py.

Run with `python3 -m unittest discover -s scripts`. The jq tests use the real
jq, as the workflow does.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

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


class OutputsTest(unittest.TestCase):
    def test_lists_changed_paths_for_the_pull_request(self) -> None:
        report = vc.Report(
            changes=[vc.Change("cut", Path("pinned/cut.json"), "https://github.com/a/b/blob/c/d")],
            errors=[("gone", "404")],
        )
        text = vc.outputs(report)
        self.assertIn("changed=true", text)
        self.assertIn("errors=1", text)
        self.assertIn(f"paths<<{vc.OUTPUT_DELIMITER}\npinned/cut.json\n{vc.OUTPUT_DELIMITER}", text)
        self.assertIn("- `cut`: `pinned/cut.json` from https://github.com/a/b/blob/c/d", text)

    def test_nothing_changed(self) -> None:
        self.assertIn("changed=false", vc.outputs(vc.Report()))


if __name__ == "__main__":
    unittest.main()
