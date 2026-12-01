"""Release integrity checks for the versioned provider contract bundle."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from hefesto import core_contracts
from hefesto.util import EXIT_INPUT, HefestoError

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "contracts" / "v0.1.0"


class ContractReleaseTests(unittest.TestCase):
    def test_real_manifest_is_reproducible_and_valid(self) -> None:
        actual = core_contracts.verify_bundle(BUNDLE)
        self.assertEqual(actual["core_version"], "0.1.0")
        self.assertEqual(actual["source_repo"], "MGarcia3849/Hefesto")
        self.assertEqual(actual["pinned_baseline_tag"], "v2.7-stable-pre-3.0")
        self.assertEqual(actual, core_contracts.build_manifest(BUNDLE))
        self.assertLessEqual({"provider_contract.json", "provider_vectors.json", "tool_manifest.schema.json"},
                             set(actual["files"]))

    def test_tampered_digest_and_missing_file_are_rejected(self) -> None:
        for mutate in ("digest", "missing"):
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as temporary:
                target = Path(temporary) / "bundle"
                shutil.copytree(BUNDLE, target)
                if mutate == "digest":
                    manifest_path = target / "manifest.json"
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    data["files"]["provider_contract.json"] = "0" * 64
                    manifest_path.write_text(json.dumps(data), encoding="utf-8")
                else:
                    (target / "provider_vectors.json").unlink()
                with self.assertRaises(HefestoError) as caught:
                    core_contracts.verify_bundle(target)
                self.assertEqual(caught.exception.code, EXIT_INPUT)

    def test_traversal_and_non_strict_semver_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "bundle"
            target.mkdir()
            manifest = {"core_version": "0.1.0", "source_repo": "repo", "pinned_baseline_tag": "tag",
                        "files": {"../outside.json": "0" * 64}}
            (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(HefestoError):
                core_contracts.verify_bundle(target)
            manifest["core_version"] = "v0.1.0"
            manifest["files"] = {"provider.json": "0" * 64}
            (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(HefestoError):
                core_contracts.verify_bundle(target)
            for invalid in ("v0.1.0", "01.2.3", "1.2", "1.2.3-beta"):
                with self.subTest(version=invalid), self.assertRaises(HefestoError):
                    core_contracts.build_manifest(target, core_version=invalid)

    def test_workflow_is_read_only_pinned_and_secret_free(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"(?m)^permissions:\s*\n\s+contents:\s*read\s*$")
        actions = re.findall(r"(?m)^\s*- uses: ([^\s]+)\s*$", workflow)
        self.assertGreaterEqual(len(actions), 2)
        self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}", item)
                                for item in actions))
        self.assertIn("python tools/dev.py lint", workflow)
        self.assertIn("verify_bundle", workflow)
        self.assertIn("python -m unittest", workflow)
        self.assertIn("python -m hefesto security", workflow)
        self.assertNotRegex(workflow.lower(), r"\bsecrets\.")


if __name__ == "__main__":
    unittest.main()
