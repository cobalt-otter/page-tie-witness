# Page Tie Witness

[中文快速开始](README.zh-CN.md) · [Prior work and a runnable comparison](PRIOR_ART.md) · [MITNC-1.0](LICENSE)

**Which rows share a page boundary but never made it into the export?** Inspect ordered JSON files locally. Supply an independent, sorted list from the same snapshot to locate absent IDs, even when a single page says it is the last one.

For example, a page ends with A at 09:00 and declares the end. The reference also contains B and C at 09:00. The report locates reference rows 2 and 3 and points back to page 1, row 1. If continuation uses the timestamp alone, a strict comparison can exclude both peers. The files cannot establish the cause.

## Quick start

Use Python 3.11+ with pip and a POSIX shell. Run these commands from the source directory. The checker reads local files and prints a report. It has no HTTP client, endpoint option or hook execution. All examples are synthetic.

### 1. Check the command and prepare dependencies

Help works before you install the dependencies.

```sh
python3 -I -B page_tie_witness.py --help
```

**Already have the wheels?** Place `wheelhouse/` next to `requirements.txt`, with the `.whl` files directly inside. Skip to step 2.

**Only have the source?** Run this download once on a connected machine with `requirements.txt`. Copy the resulting `wheelhouse/` directory to the offline machine alongside that file.

```sh
python3 -m pip download --only-binary=:all: --require-hashes -r requirements.txt -d wheelhouse
```

### 2. Install offline and try the first manifest

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links wheelhouse --only-binary=:all: --require-hashes -r requirements.txt
python -I -B page_tie_witness.py examples/complete.json
```

Expect 2 pages, 3 distinct IDs and no findings. In a new shell, activate the environment again with `. .venv/bin/activate`.

### 3. Find a missing peer or a cursor loop

Run either example separately. Both intentionally exit with **1**, which can stop a shell using `set -e`.

```sh
python -I -B page_tie_witness.py examples/hidden.json
python -I -B page_tie_witness.py examples/loop.json --json
```

| Manifest | Expected result | Exit |
| --- | --- | --- |
| [complete](examples/complete.json) | All three IDs arrived across two pages. Timestamp and ID together distinguish the boundary. | 0 |
| [hidden](examples/hidden.json) | Two IDs are absent. Both share the first sort field with the only observed row. | 1 |
| [loop](examples/loop.json) | Request cursor returns, page 2 is absent, an ID repeats, and a sort tie spans pages. | 1 |

To run the test suite, use `python -I -B -m unittest discover -s tests -v`.

## Describe a capture

Pass a **manifest** to the CLI. It lists the page files in capture order and maps fields to their locations in the data. Save the following UTF-8 JSON as `examples/custom.json` beside the page files from [complete](examples/complete.json).

```json
{
  "pages": [
    {"file": "continued.json", "cursor": null},
    {"file": "remaining.json", "cursor": "token-a"}
  ],
  "items": "/data", "id": "/id",
  "number": "/page", "next": "/next", "more": "/more",
  "order": [["/at", "desc"], ["/id", "asc"]],
  "resume_prefix": 1,
  "reference": "reference.json"
}
```

Run `python -I -B page_tie_witness.py examples/custom.json`. Setting `resume_prefix` to 1 models a strict continuation using only the timestamp. All three IDs arrived, yet `SPLIT_TIE` flags the matching timestamps at `[1, 1]` and `[2, 1]` (exit 1).

For your own export, start with `pages`, `items`, `id` and `order`. Add only the optional fields you recorded. Resolve file names from the manifest directory, even if you launch the command elsewhere.

| Field | Meaning |
| --- | --- |
| `pages` | Required. One successful export per entry in capture order. Repeated file names are allowed. Files are local relative `.json` paths below the manifest directory. Use the same entry fields throughout. |
| `items`, `id` | Required JSON Pointers. `items` selects an array of objects from each file. Use `""` for a root array. `id` selects an integer or nonempty string from an item. Integer 5 and string "5" are distinct. |
| `order` | Required list of item pointer and direction (`asc` or `desc`) pairs. Each column must contain only integers or only strings. Strings use Unicode code-point order. Normalize timestamps to one time zone, precision and fixed-width format beforehand. Escape `/` as `~1` and `~` as `~0` in pointer components. |
| `resume_prefix` | Number of leading sort fields used in a hypothetical strict continuation. Defaults to the entire order. Tokens stay opaque. |
| `reference` | Optional path to a flat JSON array sorted by the declared full order. IDs must be unique. You must verify that the independent reference uses the same filters and snapshot. |
| `number`, `page_range` | Optional page-number pointer or an integer `number` on every page entry. Use one source. Only gaps within the observed span count unless you give inclusive bounds such as `[0,9]`. Numbers must be nonnegative integers. |
| `cursor`, `next`, `more` | Optional request cursor on each entry and response pointers for the next cursor and a boolean continuation flag. A cursor is a nonempty string or `null` for no cursor. Omit unavailable sources entirely. Configured paths must resolve. |

## Read and save a report

Default text shows the first 10 observations and the first 10 risks. When a section is shortened, counts by code cover the entire section. Choose `--all` for full text or `--json` for complete JSON in scripts. The two flags are mutually exclusive. A `null` value in `summary.reference_items` means completeness was not assessed.

| Exit | Next step |
| --- | --- |
| 0 | No findings in the enabled checks. Review any skipped checks. |
| 1 | Review the report, even if it contains only risks. |
| 2 | Read stderr and correct the arguments, setup or input. A JSON syntax error points to a line and column. For `page 2 row 1 order 2`, inspect the second sort field in the first item of the second page entry. |
| 130 | Keyboard interrupt. Discard any partial output. |
| 141 | The program reading the output closed its pipe early. Rerun without that pipe to get the full report. |

If redirecting stdout, use a fresh file. Shell redirection can truncate an input file or a previous report before the checker starts. Keep only complete reports from exit 0 or 1. Discard truncated output.

## Interpret the evidence

- **Observations** describe the files. `pages` lists one-based manifest positions. Item locations are `[page position, row]`, also one-based. `numbers` contains declared page numbers. `PAGE_NUMBER_JUMP` reports the recorded transition. `ABSENT_PAGE_RANGE` accounts for pages filled in later. A repeated ID can be intentional overlap.
- **Risks** describe possible explanations. `SPLIT_TIE` compares the last and first items of successive nonempty pages. `MISSING_TIED_PEER` links an absent reference row to a matching page end at the same full key or the closest preceding key with the same prefix. If multiple edges have the same full key, the earliest captured edge represents the group. `full_order_separates` describes only that pair.
- **Cursors** are compared as recorded. A repeated outgoing token alone is a risk. If a request repeats the previous cursor despite receiving a different one, both `CURSOR_STALLED` and `CURSOR_CONTINUATION_MISMATCH` can appear. PageTrace reports one stall per repeated request value and the first longer cycle. Consecutive runs are collapsed for that cycle check. A finite recording cannot prove an endless loop.

Use trusted, static local files that fit in memory. The report prints positions, counts and supplied page numbers. It omits ID, sort and cursor values from their respective fields. Review the page-number mapping before sharing. Missing paths, malformed JSON, duplicate object keys and invalid references fail the run.

[PageTrace 0.1.0](https://github.com/Corner324/PageTrace) checks page progression, cross-page IDs, cursor stalls, cycles and end signals. The adapter checks typed IDs at their recorded row positions and compares each offered cursor with the next recorded request. It marks declared successful exports eligible internally and makes no claim about HTTP status. [python-jsonpath](https://pypi.org/project/python-jsonpath/) parses pointer components. Dependency versions and hashes are pinned because the adapter uses PageTrace's Python data model.

本分支中本项目有权授权的原创材料使用 [MITNC-1.0](LICENSE)。已发布的旧版、第三方组件和单独标注许可的快照，均保留各自的原许可。


### Markdown and exclusive output file

Add `--markdown` for a full Markdown report (mutually exclusive with `--json` and `--all`). Add `--output NEW_FILE` to write any report format to a newly created `0600` file instead of stdout. Existing files and symbolic links are never overwritten, and the output file is created only after the audit succeeds. `--version` prints the tool version and exits without reading input. Inputs are regular non-symlink `.json` files of at most 32 MiB each.
