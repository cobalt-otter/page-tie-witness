"""Check exported JSON pages offline, in the order listed in a local manifest."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
import io
import json
import os
from pathlib import Path
import re
import stat
import sys

try:
    from itertools import pairwise
    from jsonpath import JSONPointer
    from pagetrace.checks import (
        check_cursor_cycle, check_cursor_stalled,
        check_duplicate_items, check_page_progression, check_trace_ends_with_continuation,
        check_trace_ends_with_has_more,
    )
    from pagetrace.model import (
        Certainty, ItemIdentity, ItemsObservation, Observation, ObservationStatus, Page, Trace,
    )
except ImportError:
    RUNTIME_READY = False
else:
    RUNTIME_READY = True


EXAMPLE = "python -I -B page_tie_witness.py examples/complete.json"
__version__ = "1.1.0"
MAX_JSON_BYTES = 32 * 1024 * 1024


class Invalid(ValueError):
    """Messages contain positions and field roles only."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def reject_constant(_):
    raise Invalid("non-finite number")


def validate_unicode(value):
    """Escaped unpaired surrogates can survive the JSON decoder."""
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, child in value.items():
            key.encode("utf-8")
            validate_unicode(child)
    elif isinstance(value, list):
        for child in value:
            validate_unicode(child)


def read_json(path, label):
    fd = None
    try:
        before = path.lstat()
        require(path.suffix == ".json" and stat.S_ISREG(before.st_mode),
                "expected a regular .json file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode), "expected a regular .json file")
        require((before.st_dev, before.st_ino) == (st.st_dev, st.st_ino),
                "file changed while opening")
        require(st.st_size <= MAX_JSON_BYTES, f"file exceeds {MAX_JSON_BYTES}-byte size limit")
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, min(1024 * 1024, MAX_JSON_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            require(size <= MAX_JSON_BYTES, f"file exceeds {MAX_JSON_BYTES}-byte size limit")
        after = os.fstat(fd)
        require(after.st_size == st.st_size and after.st_mtime_ns == st.st_mtime_ns,
                "file changed while reading")
        os.close(fd)
        fd = None
        text = b"".join(chunks).decode("utf-8-sig")
        data = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
        if "\\ud" in text or "\\uD" in text:
            validate_unicode(data)
        return data
    except Invalid as exc:
        raise Invalid(f"{label} / {exc}") from None
    except FileNotFoundError:
        hint = "check the manifest path" if label == "manifest" else "check paths relative to the manifest"
        raise Invalid(f"{label} / file not found, {hint}") from None
    except OSError:
        raise Invalid(f"{label} / cannot read the file, check its path and permissions") from None
    except json.JSONDecodeError as exc:
        raise Invalid(f"{label} / invalid JSON at line {exc.lineno}, column {exc.colno}") from None
    except UnicodeError:
        raise Invalid(f"{label} / invalid Unicode, use UTF-8 and paired surrogate escapes") from None
    except (ValueError, RecursionError):
        raise Invalid(f"{label} / JSON value exceeds this interpreter's limits") from None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def local_json(root, name, label):
    # Keep file references relative to the manifest. Do not follow links or expand globs.
    require(isinstance(name, str) and name and not any(c in name for c in (":", "\\", "\0")),
            f"{label} / expected local file name")
    path = root
    for part in name.split("/"):
        require(part not in ("", ".", ".."), f"{label} / invalid path component")
        path = path / part
        require(not path.is_symlink(), f"{label} / symbolic link")
    return read_json(path, label)


def pointer(value, role):
    require(isinstance(value, str) and (not value or value.startswith("/")),
            f"{role} / expected a JSON Pointer starting with / or the empty string")
    parsed = JSONPointer(value)
    require(str(parsed) == value, f"{role} / use ~0 and ~1 for JSON Pointer escapes")
    return parsed.parts


def select(value, parts, label):
    # Resolve only literal members and canonical, nonnegative array indices.
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif (isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part)
              and len(part) <= 18 and int(part) < len(value)):
            value = value[int(part)]
        else:
            raise Invalid(f"{label} / path did not resolve")
    return value


@dataclass(frozen=True)
class Row:
    identity: int | str
    key: tuple
    page: int
    row: int

    @property
    def location(self):
        return [self.page, self.row]


class Layout:
    """Compile the declared paths and enforce comparable key columns across all files."""

    def __init__(self, config):
        fields = {"items", "id", "order", "pages"}
        optional = {"number", "more", "next", "reference", "resume_prefix", "page_range"}
        require(isinstance(config, dict), f"expected a manifest object with pages. Try {EXAMPLE}")
        missing = fields - config.keys()
        if missing:
            raise Invalid(f"manifest missing {', '.join(sorted(missing))}. Try {EXAMPLE}")
        require(config.keys() <= fields | optional,
                "unknown manifest field. Expected " + ", ".join(sorted(fields | optional)))
        self.paths = {k: pointer(config[k], k) for k in ("items", "id", "number", "more", "next")
                      if k in config}
        order = config["order"]
        require(isinstance(order, list) and order, "order must be a nonempty array")
        self.order = []
        for index, entry in enumerate(order, 1):
            require(isinstance(entry, list) and len(entry) == 2 and entry[1] in ("asc", "desc"),
                    f"order {index} / expected [pointer, asc or desc]")
            self.order.append((pointer(entry[0], f"order {index}"), entry[1]))
        self.prefix = config.get("resume_prefix", len(order))
        require(type(self.prefix) is int and 1 <= self.prefix <= len(order),
                "resume_prefix must select one or more leading order fields")
        self.types = None

    def rows(self, batch, page):
        label = f"page {page}" if page else "reference"
        require(isinstance(batch, list), f"{label} / expected an array")
        for n, item in enumerate(batch, 1):
            where = f"{label} row {n}"
            require(isinstance(item, dict), f"{where} / expected an object")
            identity = select(item, self.paths["id"], f"{where} id")
            require(type(identity) in (int, str) and identity != "",
                    f"{where} / id must be an integer or nonempty string")
            key = tuple(select(item, p, f"{where} order {i}")
                        for i, (p, _) in enumerate(self.order, 1))
            types = tuple(map(type, key))
            if self.types is None:
                for i, kind in enumerate(types, 1):
                    require(kind in (int, str), f"{where} order {i} / expected integer or string")
                self.types = types
            if types != self.types:
                for i, (got, expected) in enumerate(zip(types, self.types), 1):
                    if got != expected:
                        name = "integer" if expected is int else "string"
                        raise Invalid(f"{where} order {i} / expected {name} as in earlier rows")
            yield Row(identity, key, page, n)

    def inverted(self, left, right):
        for a, b, (_, direction) in zip(left.key, right.key, self.order):
            if a != b:
                return a > b if direction == "asc" else a < b
        return False


def check_order(batches, layout, facts, risks):
    previous = None
    for batch in batches:
        for row in batch:
            if previous and layout.inverted(previous, row):
                facts.append(dict(code="ORDER_INVERSION", left=previous.location, right=row.location))
            previous = row
    for left, right in pairwise(batch for batch in batches if batch):
        a, b = left[-1], right[0]
        if a.identity != b.identity and a.key[:layout.prefix] == b.key[:layout.prefix]:
            risks.append(dict(code="SPLIT_TIE", boundary=a.location, right=b.location,
                              full_order_separates=a.key != b.key))


def compare_reference(batches, reference, layout, facts, risks):
    """Find an edge at the same full key or the nearest preceding key in the tie."""
    lookup = {}
    previous = None
    for row in reference:
        if row.identity in lookup:
            first = lookup[row.identity].row
            raise Invalid(f"reference row {row.row} / duplicate id first seen at row {first}")
        if previous and layout.inverted(previous, row):
            raise Invalid(f"reference row {row.row} / out of order after row {previous.row}")
        lookup[row.identity] = row
        previous = row
    observed = set()
    edges = {}
    for batch in batches:
        for row in batch:
            observed.add(row.identity)
            expected = lookup.get(row.identity)
            if expected is None:
                facts.append(dict(code="OUTSIDE_REFERENCE", at=row.location))
            elif expected.key != row.key:
                facts.append(dict(code="KEY_CHANGED", at=row.location, reference_row=expected.row))
            elif row is batch[-1]:
                edges.setdefault(row.key, row)

    edge = None
    for row in reference:
        # Within a full-key tie, reference position says nothing about relative order.
        edge = edges.get(row.key, edge)
        if row.identity not in observed:
            facts.append(dict(code="ABSENT_FROM_EXPORT", reference_row=row.row))
            if edge and edge.key[:layout.prefix] == row.key[:layout.prefix]:
                risks.append(dict(code="MISSING_TIED_PEER", boundary=edge.location,
                                  reference_row=row.row, full_order_separates=edge.key != row.key))


def token(value, label):
    require(value is None or (isinstance(value, str) and value), f"{label} / invalid cursor")
    return value


def load_pages(config, layout, root):
    entries = config["pages"]
    require(isinstance(entries, list) and entries, "pages must be a nonempty array")
    pages, batches = [], []
    for index, entry in enumerate(entries):
        label = f"page {index + 1}"
        require(isinstance(entry, dict) and {"file"} <= entry.keys() <= {"file", "cursor", "number"},
                f"{label} / expected file and optional cursor and number")
        if entry.keys() != entries[0].keys():
            roles = ", ".join(sorted(entries[0].keys() ^ entry.keys()))
            raise Invalid(f"{label} / provide {roles} on every page or omit throughout")
        raw = local_json(root, entry["file"], label)
        data = select(raw, layout.paths["items"], f"{label} items")
        rows = list(layout.rows(data, index + 1))
        batches.append(rows)
        fields = {}
        if "number" in entry:
            require("number" not in layout.paths, "use one source for page numbers")
            require(type(entry["number"]) is int and entry["number"] >= 0,
                    f"{label} / invalid page number")
            fields["page_number"] = Observation.of("number", entry["number"])
        if "cursor" in entry:
            fields["request_cursor"] = Observation.of("cursor", token(entry["cursor"], label))
        for name, field in (("next", "next_cursor"), ("more", "has_more"), ("number", "page_number")):
            if name not in layout.paths:
                continue
            value = select(raw, layout.paths[name], f"{label} {name}")
            if name == "next":
                token(value, label)
            elif name == "more":
                require(type(value) is bool, f"{label} / more must be boolean")
            else:
                require(type(value) is int and value >= 0, f"{label} / invalid page number")
            fields[field] = Observation.of(name, value)

        # PageTrace compares identity text. JSON encoding keeps 5 and "5" distinct.
        ids = tuple(ItemIdentity(index, r.row - 1, json.dumps(r.identity)) for r in rows)
        items = ItemsObservation(ObservationStatus.OBSERVED, len(rows), ids)
        # 200 is the library's eligibility flag for a declared successful export.
        # We neither observe nor report HTTP status.
        pages.append(Page(index=index, url="", status=200, items=items, **fields))
    return tuple(pages), batches


def missing_numbers(pages, config, facts):
    if not pages[0].page_number.observed:
        require("page_range" not in config, "page_range requires page numbers")
        return
    numbers = sorted({p.page_number.value for p in pages})
    bounds = config.get("page_range", [numbers[0], numbers[-1]])
    require(isinstance(bounds, list) and len(bounds) == 2
            and all(type(n) is int and n >= 0 for n in bounds)
            and bounds[0] <= numbers[0] <= numbers[-1] <= bounds[1],
            "page_range must contain all observed page numbers")
    # Subtract observed numbers after the walk. A later page can fill an earlier gap.
    expected = bounds[0]
    for n in numbers + [bounds[1] + 1]:
        if n > expected:
            facts.append(dict(code="ABSENT_PAGE_RANGE", numbers=[expected, n - 1]))
        expected = n + 1


def first_cycle(pages, facts, risks):
    # PageTrace handles immediate stalls separately. Collapse their runs so a third
    # identical request cannot mask a later return via a different cursor.
    runs = []
    for page in pages:
        if not runs or runs[-1].request_cursor.value != page.request_cursor.value:
            runs.append(page)
        else:
            # Keep the first request location and the final response of each run.
            runs[-1] = replace(runs[-1], next_cursor=page.next_cursor)
    compact = tuple(replace(p, index=i) for i, p in enumerate(runs))
    for finding in check_cursor_cycle(Trace(compact, "cursor", "export")):
        target = facts if finding.certainty == Certainty.PROVEN else risks
        target.append(dict(code=finding.code,
                           pages=[runs[i].index + 1 for i in finding.affected_pages]))


def check_sequence(pages, batches, facts, risks):
    trace = Trace(pages, "cursor", "export")
    first_seen = {}
    for rows in batches:
        on_page = {}
        for row in rows:
            first_seen.setdefault(row.identity, row.location)
            first = on_page.setdefault(row.identity, row.location)
            if first != row.location:
                facts.append(dict(code="DUPLICATE_WITHIN_PAGE", first=first, again=row.location))

    for finding in check_duplicate_items(trace):
        first, again = finding.evidence
        identity = json.loads(first.value)
        # The adapter's encoded scalar is unambiguous. Resolve the second row from
        # its PageTrace evidence path without emitting any customer values.
        page = finding.affected_pages[1] + 1
        index = int(re.search(r"items\[(\d+)\]", again.path)[1])
        facts.append(dict(code=finding.code, first=first_seen[identity], again=[page, index + 1]))

    offered = {}
    mismatches = []
    for i, page in enumerate(pages, 1):
        if (page.next_cursor.observed and page.has_more.observed
                and page.next_cursor.is_null == page.has_more.value):
            facts.append(dict(code="CONFLICTING_END_SIGNALS", pages=[i]))
        if page.next_cursor.text is not None:
            start = offered.setdefault(page.next_cursor.text, i)
            if start != i:
                risks.append(dict(code="REPEATED_NEXT", pages=[start, i]))
        if i == len(pages):
            continue
        # PageTrace suppresses handoff errors on a stall. A repeated request can
        # also ignore a different offered token, so compare every recorded pair.
        used = pages[i].request_cursor
        if (page.next_cursor.text is not None and used.observed
                and not page.next_cursor.same_as(used)):
            mismatches.append(dict(code="CURSOR_CONTINUATION_MISMATCH", pages=[i, i + 1]))
        if page.has_more.value is False or page.next_cursor.is_null:
            facts.append(dict(code="PAGE_AFTER_END", pages=[i, i + 1]))
        if page.page_number.observed:
            # PageTrace reports its first jump. Check each pair to retain every gap.
            for finding in check_page_progression(Trace((page, pages[i]), "page", "export")):
                facts.append(dict(code=finding.code, pages=[i, i + 1],
                                  numbers=[page.page_number.value, pages[i].page_number.value]))

    checks = [check_trace_ends_with_has_more, check_trace_ends_with_continuation]
    if pages[0].request_cursor.observed:
        checks.append(check_cursor_stalled)
    for check in checks:
        for finding in check(trace):
            target = facts if finding.certainty == Certainty.PROVEN else risks
            target.append(dict(code=finding.code, pages=[i + 1 for i in finding.affected_pages]))
    facts.extend(mismatches)
    if pages[0].request_cursor.observed:
        first_cycle(pages, facts, risks)
    return len(first_seen)


def audit(path):
    config = read_json(path, "manifest")
    layout = Layout(config)
    pages, batches = load_pages(config, layout, path.parent)
    facts, risks = [], []
    distinct = check_sequence(pages, batches, facts, risks)
    missing_numbers(pages, config, facts)
    check_order(batches, layout, facts, risks)
    ref_count = None
    if "reference" in config:
        raw = local_json(path.parent, config["reference"], "reference")
        reference = list(layout.rows(raw, 0))
        compare_reference(batches, reference, layout, facts, risks)
        ref_count = len(reference)
    first = pages[0]
    number_mode = "off"
    if first.page_number.observed:
        number_mode = "declared_range" if "page_range" in config else "observed_span"
    summary = dict(pages=len(pages), items=sum(map(len, batches)), distinct_ids=distinct,
                   reference_items=ref_count, resume_prefix=layout.prefix,
                   page_numbers=number_mode, request_cursors=first.request_cursor.observed,
                   next_cursors=first.next_cursor.observed, more_flags=first.has_more.observed)
    return dict(summary=summary, observations=facts, risks=risks)


NOTES = {
    "ABSENT_FROM_EXPORT": "Reference ID absent from the export",
    "ABSENT_PAGE_RANGE": "No file for these page numbers (inclusive)",
    "CONFLICTING_END_SIGNALS": "The continuation flag and next cursor disagree",
    "CURSOR_CONTINUATION_MISMATCH": "The next request used a different cursor",
    "CURSOR_CYCLE": "The sequence returned to the same request cursor",
    "CURSOR_STALLED": "Consecutive pages used the same request cursor",
    "DUPLICATE_ITEM_ACROSS_PAGES": "ID repeated on another page",
    "DUPLICATE_WITHIN_PAGE": "ID repeated within this page",
    "KEY_CHANGED": "The ID's sort key differs from the reference",
    "MISSING_TIED_PEER": "Absent reference row tied with a page end on the resume prefix",
    "ORDER_INVERSION": "Rows run against the declared order",
    "OUTSIDE_REFERENCE": "Exported ID absent from the reference",
    "PAGE_AFTER_END": "A page follows an end signal",
    "PAGE_NUMBER_JUMP": "Page number did not advance by one",
    "REPEATED_NEXT": "A response offered a previously seen cursor",
    "SPLIT_TIE": "Different IDs share the resume prefix across pages",
    "TRACE_ENDS_WITH_CONTINUATION": "Export stopped with a next cursor",
    "TRACE_ENDS_WITH_HAS_MORE": "Export stopped with more results signalled",
}


PREVIEW = 10


def display(report, show_all):
    counts = report["summary"]
    print(f"Pages {counts['pages']}  /  Rows {counts['items']}  /  Distinct IDs {counts['distinct_ids']}")
    unchecked = [key.replace("_", " ") for key in
                 ("page_numbers", "request_cursors", "next_cursors", "more_flags")
                 if counts[key] in ("off", False)]
    if unchecked:
        print(", ".join(unchecked).capitalize() + " not checked.")
    if counts["reference_items"] is None:
        print("No reference supplied. Completeness was not assessed.")
    else:
        print(f"Compared with {counts['reference_items']} reference rows.")
    for kind in ("observations", "risks"):
        events = report[kind]
        print(f"\n{kind.capitalize()} ({len(events)})")
        if not show_all and len(events) > PREVIEW:
            print(f"  Showing the first {PREVIEW}. Use --all or --json for every location.")
            for code, total in Counter(e["code"] for e in events).items():
                print(f"  {code}={total}")
            events = events[:PREVIEW]
        for event in events:
            detail = " ".join(f"{k}={v}" for k, v in event.items() if k != "code")
            print(f"  {event['code']}  {NOTES[event['code']]}\n    {detail}")


def render_markdown(report):
    """Render full findings without IDs, sort keys or cursor values."""
    s = report["summary"]
    ref = s["reference_items"]
    lines = [
        "# Page Tie Witness report", "",
        "| Metric | Value |", "| --- | --- |",
        f"| Pages | {s['pages']} |",
        f"| Rows | {s['items']} |",
        f"| Distinct IDs | {s['distinct_ids']} |",
        f"| Reference items | {ref if ref is not None else 'not assessed'} |",
        f"| Resume prefix | {s['resume_prefix']} |",
        f"| Page numbers | {s['page_numbers']} |",
        f"| Request cursors checked | {s['request_cursors']} |",
        f"| Next cursors checked | {s['next_cursors']} |",
        f"| More flags checked | {s['more_flags']} |",
        "",
    ]
    for kind in ("observations", "risks"):
        events = report[kind]
        lines.extend([f"## {kind.capitalize()} ({len(events)})", ""])
        for event in events:
            detail = ", ".join(f"{k}={v}" for k, v in event.items() if k != "code")
            lines.append(f"- `{event['code']}`: {NOTES[event['code']]} ({detail})")
        lines.append("")
    return "\n".join(lines)


def write_exclusive(path, text):
    """Create a brand-new 0600 file; clean up our own partial file on failure."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(text.encode("utf-8"))
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.close(fd)
        fd = None
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""From the project directory with Python 3.11+ and requirements.txt installed:
  {EXAMPLE}
  python -I -B page_tie_witness.py examples/hidden.json --json

Exit codes
  0  No findings in enabled checks
  1  Observations or risks to review
  2  Invalid input, arguments or setup

See README.md or README.zh-CN.md for offline setup and field mappings.""")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("manifest", type=Path, help="JSON with pages, items, id and order")
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", help="emit the full JSON report")
    formats.add_argument("--markdown", action="store_true", help="emit a full Markdown report")
    formats.add_argument("--all", action="store_true",
                         help=f"show all text details (default: {PREVIEW} per section)")
    parser.add_argument("--output", type=Path, default=None,
                        help="exclusively create a new report file (never overwrite)")
    if len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args()
    if sys.version_info < (3, 11) or not RUNTIME_READY:
        print("Use Python 3.11+ and install requirements.txt in the active environment.\n"
              "See README.md or README.zh-CN.md for offline setup.", file=sys.stderr)
        return 2
    try:
        result = audit(args.manifest)
    except Invalid as exc:
        print(f"Invalid input / {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError):
        print("Invalid input / unreadable path or JSON value", file=sys.stderr)
        return 2

    if args.markdown:
        rendered = render_markdown(result)
    elif args.json:
        rendered = json.dumps(result, indent=2) + "\n"
    else:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            display(result, args.all)
        rendered = buffer.getvalue()

    code = int(bool(result["observations"] or result["risks"]))
    if args.output is not None:
        try:
            write_exclusive(args.output, rendered)
        except OSError:
            print("Output error / cannot exclusively create a new file there", file=sys.stderr)
            return 2
        return code
    sys.stdout.write(rendered)
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Interrupted. Discard any incomplete output.", file=sys.stderr)
        sys.exit(130)
    except BrokenPipeError:
        # A downstream consumer such as head stopped reading.
        try:
            sys.stdout.close()
        except BrokenPipeError:
            pass
        sys.exit(141)
