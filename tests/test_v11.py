"""Tests for bounded safe reads, --markdown, --output and --version."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "page_tie_witness.py"
EXAMPLES = ROOT / "examples"
SUMMARY_KEYS = {
    "pages", "items", "distinct_ids", "reference_items", "resume_prefix",
    "page_numbers", "request_cursors", "next_cursors", "more_flags",
}


def invoke(path, *options):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), str(path), *options],
        capture_output=True, text=True, timeout=10, check=False,
    )


class HardeningAndFeatureTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "manifest.json"

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def manifest(self, *batches, **extra):
        pages = []
        for i, rows in enumerate(batches):
            name = f"{len(batches) - i}.json"
            self.write(name, {"data": rows})
            pages.append({"file": name})
        return dict(pages=pages, items="/data", id="/id",
                    order=[["/at", "desc"], ["/id", "asc"]], **extra)

    def write_manifest(self, cfg):
        self.write(self.path.name, cfg)
        return self.path

    def test_version_works_before_setup(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(SCRIPT), "--version"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1.1.0", result.stdout)

    def test_default_json_schema_keys_unchanged(self):
        result = invoke(self.write_manifest(self.manifest([{"at": 1, "id": "A"}])), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(set(data), {"summary", "observations", "risks"})
        self.assertEqual(set(data["summary"]), SUMMARY_KEYS)

    def test_default_text_output_and_exit_codes_unchanged(self):
        clean = invoke(EXAMPLES / "complete.json")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertIn("Pages 2", clean.stdout)
        self.assertNotIn("# Page Tie Witness", clean.stdout)
        dirty = invoke(EXAMPLES / "hidden.json")
        self.assertEqual(dirty.returncode, 1, dirty.stderr)
        self.assertIn("Observations (", dirty.stdout)
        self.assertIn("MISSING_TIED_PEER", dirty.stdout)

    def test_markdown_clean_report_and_secret_redaction(self):
        cfg = self.manifest([{"at": 1, "id": "SECRET_ID_123"}])
        cfg["pages"][0]["cursor"] = "SECRET_CURSOR_XYZ"
        result = invoke(self.write_manifest(cfg), "--markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("# Page Tie Witness report"))
        self.assertIn("| Pages | 1 |", result.stdout)
        self.assertIn("## Observations (0)", result.stdout)
        self.assertNotIn("SECRET_CURSOR_XYZ", result.stdout)
        self.assertNotIn("SECRET_ID_123", result.stdout)

    def test_markdown_findings_locations_and_exit_one(self):
        rows = [{"at": 7, "id": "SECRET_PEER_A"}, {"at": 7, "id": "SECRET_PEER_B"}]
        self.write("ref.json", rows)
        cfg = self.manifest(rows[:1], reference="ref.json", resume_prefix=1)
        result = invoke(self.write_manifest(cfg), "--markdown")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("## Observations (1)", result.stdout)
        self.assertIn("## Risks (1)", result.stdout)
        self.assertIn("ABSENT_FROM_EXPORT", result.stdout)
        self.assertIn("reference_row=2", result.stdout)
        self.assertNotIn("SECRET_PEER_B", result.stdout)

    def test_markdown_flag_conflicts_exit_two(self):
        for opts in (("--markdown", "--json"), ("--markdown", "--all")):
            result = invoke(EXAMPLES / "complete.json", *opts)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("Traceback", result.stderr)

    def test_output_json_creates_new_file_without_stdout(self):
        clean_path = self.write_manifest(self.manifest([{"at": 1, "id": "A"}]))
        expected = json.loads(invoke(clean_path, "--json").stdout)
        out = self.root / "clean-report.json"
        result = invoke(clean_path, "--json", "--output", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), expected)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_output_preserves_exit_one_for_findings(self):
        self.write("p1.json", {"data": [{"at": 7, "id": 1}]})
        self.write("p2.json", {"data": [{"at": 7, "id": 2}]})
        cfg = dict(pages=[{"file": "p1.json"}, {"file": "p2.json"}],
                   items="/data", id="/id",
                   order=[["/at", "desc"], ["/id", "asc"]], resume_prefix=1)
        manifest = self.write_manifest(cfg)
        out = self.root / "findings.json"
        result = invoke(manifest, "--json", "--output", str(out))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["risks"][0]["code"], "SPLIT_TIE")

    def test_output_never_overwrites_existing_regular_file(self):
        out = self.root / "existing.json"
        out.write_bytes(b"SENTINEL-DO-NOT-CLOBBER")
        result = invoke(EXAMPLES / "complete.json", "--json", "--output", str(out))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("Output error", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(out.read_bytes(), b"SENTINEL-DO-NOT-CLOBBER")

    @unittest.skipUnless(os.name == "posix", "POSIX symlink semantics")
    def test_output_refuses_symlinks_and_preserves_victim(self):
        victim = self.root / "victim.json"
        victim.write_bytes(b"VICTIM-INTACT")
        link = self.root / "link.json"
        link.symlink_to(victim)
        dangling = self.root / "dangling.json"
        dangling.symlink_to(self.root / "missing-target.json")
        for target in (link, dangling):
            result = invoke(EXAMPLES / "complete.json", "--json", "--output", str(target))
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
        self.assertEqual(victim.read_bytes(), b"VICTIM-INTACT")
        self.assertTrue(link.is_symlink())
        self.assertTrue(dangling.is_symlink())
        self.assertFalse((self.root / "missing-target.json").exists())

    def test_output_is_not_created_on_invalid_input(self):
        manifest = self.write_manifest(self.manifest([]) | {"pages": []})
        out = self.root / "never-created.json"
        result = invoke(manifest, "--json", "--output", str(out))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertFalse(out.exists())

    def test_output_cannot_target_input_manifest(self):
        original = json.dumps(self.manifest([{"at": 1, "id": "A"}])).encode("utf-8")
        self.path.write_bytes(original)
        result = invoke(self.path, "--json", "--output", str(self.path))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.path.read_bytes(), original)

    def test_output_markdown_and_text_match_stdout(self):
        for extra in (("--markdown",), ()):
            direct = invoke(EXAMPLES / "complete.json", *extra)
            self.assertEqual(direct.returncode, 0)
            out = self.root / ("out.md" if extra else "out.txt")
            saved = invoke(EXAMPLES / "complete.json", *extra, "--output", str(out))
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stdout, "")
            self.assertEqual(out.read_text(encoding="utf-8"), direct.stdout)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires mkfifo")
    def test_fifo_page_is_rejected_without_blocking(self):
        fifo = self.root / "pipe.json"
        os.mkfifo(fifo)
        manifest = self.write_manifest(self.manifest([]) | {"pages": [{"file": "pipe.json"}]})
        result = invoke(manifest, "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("Invalid input", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_oversized_json_rejected_before_parsing(self):
        big = self.root / "big.json"
        with open(big, "wb") as handle:
            handle.truncate(32 * 1024 * 1024 + 1)
        manifest = self.write_manifest(self.manifest([]) | {"pages": [{"file": "big.json"}]})
        result = invoke(manifest, "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("size limit", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
