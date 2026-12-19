"""Exercise the documented entry point in a fresh interpreter for each run."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "page_tie_witness.py"
EXAMPLES = ROOT / "examples"


def invoke(path, *options):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), str(path), *options],
        capture_output=True, text=True, timeout=10, check=False,
    )


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "manifest.json"

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def manifest(self, *batches, **extra):
        # Reverse lexical order is intentional. Never sort the file names.
        pages = []
        for i, rows in enumerate(batches):
            name = f"{len(batches) - i}.json"
            self.write(name, {"data": rows})
            pages.append({"file": name})
        return dict(pages=pages, items="/data", id="/id",
                    order=[["/at", "desc"], ["/id", "asc"]], **extra)

    def report(self, config, status=1):
        if isinstance(config, dict):
            self.write(self.path.name, config)
            config = self.path
        result = invoke(config, "--json")
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_utf8_bom_on_manifest_page_and_reference(self):
        rows = [{"at": 1, "id": "A"}]
        config = self.manifest(rows, reference="ref.json")
        self.write("ref.json", rows)
        expected = self.report(config, 0)
        for path in (self.path, self.root / "1.json", self.root / "ref.json"):
            path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        self.assertEqual(self.report(self.path, 0), expected)

    def test_terminal_page_can_hide_two_tied_peers(self):
        result = self.report(EXAMPLES / "hidden.json")
        self.assertEqual(result["observations"], [
            {"code": "ABSENT_FROM_EXPORT", "reference_row": 2},
            {"code": "ABSENT_FROM_EXPORT", "reference_row": 3},
        ])
        self.assertEqual(result["risks"], [
            {"code": "MISSING_TIED_PEER", "boundary": [1, 1], "reference_row": i,
             "full_order_separates": True} for i in (2, 3)
        ])

    def test_full_tuple_resolves_tie_and_all_identities_arrive(self):
        report = self.report(EXAMPLES / "complete.json", 0)
        self.assertEqual(report["observations"] + report["risks"], [])
        self.assertEqual(report["summary"]["reference_items"], 3)
        self.assertEqual(report["summary"]["distinct_ids"], 3)

    def test_split_on_prefix_is_only_a_risk_without_reference(self):
        cfg = self.manifest([{"at": 7, "id": 2}], [{"at": 7, "id": 18}], resume_prefix=1)
        report = self.report(cfg)
        self.assertEqual(report["observations"], [])
        self.assertIsNone(report["summary"]["reference_items"])
        self.assertEqual(report["risks"], [
            {"code": "SPLIT_TIE", "boundary": [1, 1], "right": [2, 1],
             "full_order_separates": True}
        ])

    def test_an_unseen_id_does_not_imply_a_tie_with_a_different_key(self):
        self.write("ref.json", [{"at": 9, "id": 4}, {"at": 8, "id": 5}])
        cfg = self.manifest([{"at": 9, "id": 4}], reference="ref.json", resume_prefix=1)
        report = self.report(cfg)
        self.assertEqual(report["observations"], [
            {"code": "ABSENT_FROM_EXPORT", "reference_row": 2}
        ])
        self.assertFalse(report["risks"])

    def test_missing_peer_uses_closest_prior_page_end_not_a_later_one(self):
        rows = [{"at": 2, "id": i} for i in (1, 2, 3, 4, 5)]
        self.write("ref.json", rows)
        report = self.report(self.manifest(rows[:1], rows[1:2], rows[3:],
                                           reference="ref.json", resume_prefix=1))
        risks = [r for r in report["risks"] if r["code"] == "MISSING_TIED_PEER"]
        self.assertEqual(len(risks), 1)
        self.assertEqual((risks[0]["boundary"], risks[0]["reference_row"]), ([2, 1], 3))

    def test_no_false_complete_claim_when_only_one_row_and_no_reference(self):
        cfg = self.manifest([{"at": 7, "id": 2000}])
        self.write(self.path.name, cfg)
        result = invoke(self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not assessed", result.stdout)
        self.assertNotIn("2000", result.stdout)

    def test_unexpected_and_changed_ids_are_located_without_inventing_ties(self):
        self.write("ref.json", [{"at": 3, "id": 1}, {"at": 3, "id": 2}])
        report = self.report(self.manifest([{"at": 4, "id": 9}, {"at": 4, "id": 1}],
                                           reference="ref.json", resume_prefix=1))
        self.assertEqual(report["observations"], [
            {"code": "ORDER_INVERSION", "left": [1, 1], "right": [1, 2]},
            {"code": "OUTSIDE_REFERENCE", "at": [1, 1]},
            {"code": "KEY_CHANGED", "at": [1, 2], "reference_row": 1},
            {"code": "ABSENT_FROM_EXPORT", "reference_row": 2},
        ])
        self.assertFalse(report["risks"])

    def reject(self, cfg):
        self.write(self.path.name, cfg)
        result = invoke(self.path, "--json")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("Invalid input", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_bad_config_never_looks_like_a_clean_run(self):
        for update in ({"pages": []}, {"unknown": 1}, {"resume_prefix": 0},
                       {"resume_prefix": True}, {"resume_prefix": 3},
                       {"order": []}, {"order": [["/at", "up"]]},
                       {"id": "id"}, {"id": "/~2"}, {"items": None}):
            with self.subTest(update=update):
                self.reject(self.manifest([]) | update)

    def test_invalid_data_is_not_skipped(self):
        for rows in (None, [1], [{"at": 3}], [{"at": 3, "id": True}],
                     [{"id": 1, "at": 1.25}], [{"id": 2, "at": None}],
                     [{"id": 1, "at": 9}, {"id": 2, "at": "8"}]):
            with self.subTest(rows=rows):
                self.reject(self.manifest(rows))

    def test_explicit_file_boundary_and_no_remote_paths(self):
        for name in ("../outside.json", "/tmp/absolute.json", "https://sample.invalid/p.json",
                     "missing.json", "not-json.txt", "folder\\page.json"):
            with self.subTest(name=name):
                self.reject(self.manifest([]) | {"pages": [{"file": name}]})
        self.write("source.json", {"data": []})
        (self.root / "link.json").symlink_to(self.root / "source.json")
        self.reject(self.manifest([]) | {"pages": [{"file": "link.json"}]})

    def test_duplicate_keys_and_malformed_json_never_pass(self):
        cfg = self.manifest([])
        for data in ('{"data":[],"data":[]}', '{"data":[],"x":NaN}', '{'):
            (self.root / "1.json").write_text(data, encoding="utf-8")
            self.reject(cfg)

    def test_reference_must_be_unique_and_in_declared_order(self):
        rows = [{"at": 9, "id": 4}, {"at": 8, "id": 5}]
        cfg = self.manifest(rows, reference="ref.json")
        for reference in (rows[::-1], [rows[0], rows[0]], {"data": rows}):
            self.write("ref.json", reference)
            self.reject(cfg)

    def test_inverted_order_across_empty_page_has_original_positions(self):
        cfg = self.manifest([{"at": 1, "id": 2}], [], [{"at": 2, "id": 8}])
        report = self.report(cfg)
        self.assertEqual(report["observations"], [
            {"code": "ORDER_INVERSION", "left": [1, 1], "right": [3, 1]}
        ])

    def test_escaped_keys_root_array_and_equal_full_keys(self):
        cfg = self.manifest([], [])
        self.write("2.json", [{"i/d": "x", "~stamp": [7]}])
        self.write("1.json", [{"i/d": "y", "~stamp": [7]}])
        cfg.update(items="", id="/i~1d", order=[["/~0stamp/0", "asc"]])
        report = self.report(cfg)
        self.assertFalse(report["observations"])
        self.assertFalse(report["risks"][0]["full_order_separates"])

    def test_distinct_types_and_duplicate_locations(self):
        cfg = self.manifest([{"at": 3, "id": 5}, {"at": 2, "id": "5"}],
                            [{"at": 1, "id": 5}, {"at": 0, "id": 5}])
        cfg["order"] = [["/at", "desc"]]
        report = self.report(cfg)
        self.assertEqual(report["summary"]["distinct_ids"], 2)
        self.assertIn({"code": "DUPLICATE_ITEM_ACROSS_PAGES", "first": [1, 1],
                       "again": [2, 1]}, report["observations"])
        self.assertIn({"code": "DUPLICATE_WITHIN_PAGE", "first": [2, 1],
                       "again": [2, 2]}, report["observations"])

    def test_all_page_jumps_include_numeric_evidence_even_after_rewind(self):
        cfg = self.manifest([], [], [], number="/n")
        for name, number in zip(("3.json", "2.json", "1.json"), [1, 4, 2]):
            self.write(name, {"n": number, "data": []})
        self.assertEqual(self.report(cfg)["observations"], [
            {"code": "PAGE_NUMBER_JUMP", "pages": [1, 2], "numbers": [1, 4]},
            {"code": "PAGE_NUMBER_JUMP", "pages": [2, 3], "numbers": [4, 2]},
            {"code": "ABSENT_PAGE_RANGE", "numbers": [3, 3]},
        ])

    def test_loop_and_broken_handoff_do_not_echo_values(self):
        cfg = self.manifest([], [], [], [], next="/out")
        for index, (page, cursor, outgoing) in enumerate(zip(
                cfg["pages"], [None, "PRIVATE-A", "PRIVATE-B", "PRIVATE-A"],
                ["PRIVATE-A", "PRIVATE-Z", "PRIVATE-A", None])):
            page["cursor"] = cursor
            self.write(page["file"], {"out": outgoing,
                                      "data": [{"id": f"PRIVATE-{index}", "at": -index}]})
        report = self.report(cfg)
        self.assertIn({"code": "CURSOR_CYCLE", "pages": [2, 4]}, report["observations"])
        self.assertIn({"code": "CURSOR_CONTINUATION_MISMATCH", "pages": [2, 3]},
                      report["observations"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertNotIn("PRIVATE", invoke(self.path).stdout)

    def test_request_stall_and_early_end(self):
        cfg = self.manifest([], [], more="/more", next="/out")
        for page in cfg["pages"]:
            page["cursor"] = "K"
            self.write(page["file"], {"data": [], "more": True, "out": "K"})
        observations = self.report(cfg)["observations"]
        self.assertIn({"code": "CURSOR_STALLED", "pages": [1, 2]}, observations)
        self.assertIn({"code": "TRACE_ENDS_WITH_HAS_MORE", "pages": [2]}, observations)

    def test_output_only_repeat_is_not_a_proven_request_cycle(self):
        cfg = self.manifest([], [], next="/out")
        for page in cfg["pages"]:
            self.write(page["file"], {"data": [], "out": "a"})
        report = self.report(cfg)
        self.assertIn({"code": "REPEATED_NEXT", "pages": [1, 2]}, report["risks"])
        self.assertEqual(report["observations"], [
            {"code": "TRACE_ENDS_WITH_CONTINUATION", "pages": [2]}
        ])

    def test_continuation_after_declared_end(self):
        cfg = self.manifest([], [], more="/more", next="/out")
        for page in cfg["pages"]:
            self.write(page["file"], {"data": [], "more": False, "out": None})
        self.assertIn({"code": "PAGE_AFTER_END", "pages": [1, 2]},
                      self.report(cfg)["observations"])

    def test_reject_ambiguous_continuation_metadata(self):
        cfg = self.manifest([], [])
        cfg["pages"][0]["cursor"] = None
        self.reject(cfg)
        for name, value in (("number", True), ("more", 1), ("next", []), ("next", "")):
            cfg = self.manifest([], **{name: "/meta"})
            self.write("1.json", {"data": [], "meta": value})
            self.reject(cfg)

    def test_equal_full_keys_are_unordered_even_in_the_reference(self):
        a, b = {"id": 1, "at": 7}, {"id": 2, "at": 7}
        cfg = self.manifest([a], reference="all.json")
        cfg["order"] = [["/at", "asc"]]
        for reference, missing in (([a, b], 2), ([b, a], 1)):
            self.write("all.json", reference)
            report = self.report(cfg)
            self.assertEqual(report["risks"], [
                {"code": "MISSING_TIED_PEER", "boundary": [1, 1],
                 "reference_row": missing, "full_order_separates": False}
            ])

    def test_empty_pages_do_not_break_a_shared_boundary(self):
        cfg = self.manifest([{"id": 1, "at": 7}], [], [{"id": 2, "at": 7}], resume_prefix=1)
        self.assertEqual(self.report(cfg)["risks"], [
            {"code": "SPLIT_TIE", "boundary": [1, 1], "right": [3, 1],
             "full_order_separates": True}
        ])

    def test_consecutive_stall_is_not_a_longer_cycle(self):
        cfg = self.manifest([], [], [], [], [], [])
        for page, value in zip(cfg["pages"], (None, "A", "A", "A", "B", "A")):
            page["cursor"] = value
        self.assertEqual(self.report(cfg)["observations"], [
            {"code": "CURSOR_STALLED", "pages": [2, 3]},
            {"code": "CURSOR_CYCLE", "pages": [2, 6]},
        ])
        cfg["pages"] = cfg["pages"][:4]
        self.assertEqual(self.report(cfg)["observations"], [
            {"code": "CURSOR_STALLED", "pages": [2, 3]}
        ])

    def test_explicit_limits_show_head_and_tail_gaps_without_expanding_them(self):
        cfg = self.manifest([], [], page_range=[0, 10**12])
        cfg["pages"][0]["number"] = 2
        cfg["pages"][1]["number"] = 3
        self.assertEqual(self.report(cfg)["observations"], [
            {"code": "ABSENT_PAGE_RANGE", "numbers": [0, 1]},
            {"code": "ABSENT_PAGE_RANGE", "numbers": [4, 10**12]}
        ])

    def test_invalid_page_ranges_or_conflicting_sources_are_errors(self):
        cfg = self.manifest([], page_range=[3, 2])
        cfg["pages"][0]["number"] = 2
        self.reject(cfg)
        self.reject(cfg | {"page_range": [1, 2], "number": "/page"})
        self.reject(self.manifest([], page_range=[1, 2]))

    def test_conflicting_end_signals_are_visible(self):
        cfg = self.manifest([], more="/more", next="/out")
        self.write("1.json", {"data": [], "more": True, "out": None})
        self.assertIn({"code": "CONFLICTING_END_SIGNALS", "pages": [1]},
                      self.report(cfg)["observations"])

    def test_loop_example_is_checked_without_disclosing_tokens(self):
        report = self.report(EXAMPLES / "loop.json")
        self.assertEqual(report["summary"].get("page_numbers"), "observed_span")
        self.assertTrue(report["summary"]["request_cursors"])
        self.assertIn({"code": "CURSOR_CYCLE", "pages": [1, 3]}, report["observations"])
        self.assertIn({"code": "ABSENT_PAGE_RANGE", "numbers": [2, 2]}, report["observations"])
        self.assertIn({"code": "DUPLICATE_ITEM_ACROSS_PAGES", "first": [1, 1],
                       "again": [3, 1]}, report["observations"])
        result = invoke(EXAMPLES / "loop.json")
        self.assertIn("same request cursor", result.stdout)
        self.assertNotIn("alpha", result.stdout)

    def test_disabled_sources_are_visible_even_on_clean_run(self):
        cfg = self.manifest([])
        summary = self.report(cfg, 0)["summary"]
        self.assertEqual(summary.get("page_numbers"), "off")
        self.assertIs(summary.get("request_cursors"), False)
        self.assertIs(summary.get("next_cursors"), False)
        self.assertIs(summary.get("more_flags"), False)
        self.assertIn("not checked", invoke(self.path).stdout)

    def test_cli_does_not_attempt_socket_calls_child_processes_or_writes(self):
        # Run the same script with a Python audit hook installed before imports.
        guard = """
import os, runpy, sys
def guard(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.system")):
        raise AssertionError(event)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise AssertionError("write")
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        for example, expected in (("complete", 0), ("hidden", 1), ("loop", 1)):
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", guard, str(SCRIPT),
                 str(EXAMPLES / f"{example}.json"), "--json"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertIn("summary", json.loads(result.stdout))

    def test_missing_runtime_is_a_setup_error_not_an_audit_finding(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(SCRIPT), str(EXAMPLES / "complete.json")],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("requirements.txt", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_prefix_only_risk_with_no_actual_difference(self):
        rows = [{"id": key, "at": 9} for key in ("A", "B")]
        self.write("all.json", rows)
        cfg = self.manifest(rows[:1], rows[1:], reference="all.json", resume_prefix=1)
        report = self.report(cfg)
        self.assertEqual(report["observations"], [])
        self.assertEqual([item["code"] for item in report["risks"]], ["SPLIT_TIE"])
        self.report(cfg | {"resume_prefix": 2}, 0)

    def test_help_works_before_setup_and_explains_exit_codes(self):
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(SCRIPT), "--help"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("examples/complete.json", result.stdout)
        for code in ("0", "1", "2"):
            self.assertIn(code, result.stdout)
        self.assertIn("requirements.txt", result.stdout)

    def test_no_arguments_or_wrong_input_guides_to_a_manifest(self):
        for args in ([], [EXAMPLES / "first.json"], [EXAMPLES / "reference.json"]):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
                self.assertIn("examples/complete.json", result.stderr)
                self.assertIn("manifest", result.stderr)

    def diagnostic(self, cfg, *parts):
        self.write(self.path.name, cfg)
        result = invoke(self.path, "--json")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("NEVER_PRINT", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        for part in parts:
            self.assertIn(part, result.stderr, result.stderr)

    def test_diagnostics_name_only_known_config_roles(self):
        cfg = self.manifest([])
        self.diagnostic(cfg | {"items": "$.NEVER_PRINT"}, "items", "Pointer")
        self.diagnostic(cfg | {"order": [["/at", "desc"], ["NEVER_PRINT", "asc"]]},
                        "order 2", "Pointer")
        self.diagnostic(cfg | {"NEVER_PRINT": 7}, "unknown", "manifest")
        del cfg["order"]
        self.diagnostic(cfg, "missing", "order")

    def test_second_page_error_positions_and_redaction(self):
        cfg = self.manifest([{"at": 2, "id": 1}], [{"at": 1, "id": "NEVER_PRINT"}])
        self.diagnostic(cfg, "page 2", "row 1", "order 2", "integer")
        (self.root / "1.json").write_text('{"data":[\n{"id":"NEVER_PRINT",}\n]}')
        self.diagnostic(cfg, "page 2", "line 2", "column")
        (self.root / "1.json").write_bytes(b'{"data":["\xff"]}')
        self.diagnostic(cfg, "page 2", "UTF-8")
        cfg["pages"][1]["file"] = "NEVER_PRINT.json"
        self.diagnostic(cfg, "page 2", "not found", "manifest")
        cfg["pages"][0]["cursor"] = None
        self.diagnostic(cfg, "page 2", "cursor")

    def test_reference_errors_identify_rows_not_ids(self):
        cfg = self.manifest([], reference="ref.json")
        a = {"id": "NEVER_PRINT", "at": 8}
        b = {"id": "b", "at": 7}
        self.write("ref.json", [a, b, a])
        self.diagnostic(cfg, "reference", "row 3", "duplicate", "row 1")
        self.write("ref.json", [b, a])
        self.diagnostic(cfg, "reference", "row 2", "order")

    def test_stall_does_not_hide_a_different_offered_cursor(self):
        cfg = self.manifest([], [], [], [], [], next="/out")
        for entry, used, offered in zip(cfg["pages"], ["A", "A", "A", "B", None],
                                        ["B", "C", "D", "E", None]):
            entry["cursor"] = used
            self.write(entry["file"], {"data": [], "out": offered})
        facts = self.report(cfg)["observations"]
        self.assertEqual([f["pages"] for f in facts if f["code"] == "CURSOR_STALLED"], [[1, 2]])
        self.assertEqual([f["pages"] for f in facts if f["code"] == "CURSOR_CONTINUATION_MISMATCH"],
                         [[1, 2], [2, 3], [3, 4], [4, 5]])
        cfg["pages"] = cfg["pages"][:2]
        self.write("5.json", {"data": [], "out": "A"})
        self.write("4.json", {"data": [], "out": None})
        self.assertEqual(self.report(cfg)["observations"],
                         [{"code": "CURSOR_STALLED", "pages": [1, 2]}])

    def test_damaged_unicode_is_not_accepted_as_an_identity(self):
        self.diagnostic(self.manifest([{"at": 1, "id": "\ud800"}]), "page 1", "Unicode")
        self.report(self.manifest([{"at": 1, "id": "\U0001f642"}]), 0)
        self.report(self.manifest([{"at": 1, "id": r"\ud800"}]), 0)

    def test_interrupt_during_second_read_never_emits_partial_audit(self):
        cfg = self.manifest([{"at": 0, "id": 1}], [])
        self.write(self.path.name, cfg)
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        runner = """
import runpy, sys
target = sys.argv.pop(1)
sys.argv = sys.argv[1:]
def interrupt(event, args):
    if event == "open" and args[0] == target:
        raise KeyboardInterrupt
sys.addaudithook(interrupt)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-c", runner, str(self.root / "1.json"),
                                 str(SCRIPT), str(self.path), "--json"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("Interrupted", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_cycle_confidence_uses_last_offer_of_the_stalled_run(self):
        cfg = self.manifest([], [], [], [], next="/out")
        for entry, used, offered in zip(cfg["pages"], ["A", "B", "B", "A"],
                                        ["B", "B", None, None]):
            entry["cursor"] = used
            self.write(entry["file"], {"data": [], "out": offered})
        cycle = {"code": "CURSOR_CYCLE", "pages": [1, 4]}
        report = self.report(cfg)
        self.assertIn(cycle, report["risks"])
        self.assertNotIn(cycle, report["observations"])
        self.write("2.json", {"data": [], "out": "A"})
        self.assertIn(cycle, self.report(cfg)["observations"])

    def test_text_preview_keeps_counts_and_full_report_modes(self):
        rows = [{"id": n, "at": 7} for n in range(26)]
        self.write("all.json", rows)
        cfg = self.manifest(rows[:1], reference="all.json", resume_prefix=1)
        report = self.report(cfg)
        self.assertEqual(len(report["observations"]), 25)
        self.assertEqual(len(report["risks"]), 25)
        limited = invoke(self.path)
        self.assertEqual(limited.returncode, 1)
        self.assertIn("Observations (25)", limited.stdout)
        self.assertIn("Risks (25)", limited.stdout)
        self.assertIn("--all", limited.stdout)
        self.assertIn("ABSENT_FROM_EXPORT=25", limited.stdout)
        self.assertIn("MISSING_TIED_PEER=25", limited.stdout)
        self.assertEqual(limited.stdout.count("reference_row="), 20)
        full = invoke(self.path, "--all")
        self.assertEqual(full.returncode, 1)
        self.assertEqual(full.stdout.count("reference_row="), 50)
        self.assertEqual(invoke(self.path, "--json", "--all").returncode, 2)

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "POSIX pipe status")
    def test_early_consumer_close_has_no_broken_pipe_traceback(self):
        import os
        self.write("all.json", [{"id": i, "at": 1} for i in range(2000)])
        self.write(self.path.name, self.manifest([], reference="all.json"))
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as output:
            result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), str(self.path),
                                     "--json"], stdout=output, stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(result.returncode, 141, result.stderr)
        self.assertFalse(result.stderr)

    def test_large_typed_ids_and_repeats_are_located_in_capture_order(self):
        ids = [2**80, str(2**80), 0, "0"]
        group = [{"id": k, "at": 5} for k in ids]
        cfg = self.manifest(group, group[1:3], group[1:2] * 2)
        cfg["order"] = [["/at", "asc"]]
        report = self.report(cfg)
        self.assertEqual(report["summary"]["distinct_ids"], 4)
        self.assertEqual([(e["first"], e["again"]) for e in report["observations"]], [
            ([3, 1], [3, 2]), ([1, 2], [2, 1]), ([1, 3], [2, 2]),
            ([1, 2], [3, 1]), ([1, 2], [3, 2]),
        ])
