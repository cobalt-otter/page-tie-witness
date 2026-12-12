# What to reuse / 先前工作与取舍

## Three close projects / 三个最接近的项目

| Project and first-party material | Steps it already covers | When it fits |
| --- | --- | --- |
| [PageTrace](https://github.com/Corner324/PageTrace) · [invariants](https://github.com/Corner324/PageTrace/blob/main/specs/invariants.md) · [JSONL v1](https://github.com/Corner324/PageTrace/blob/main/specs/formats/jsonl-v1.md) | Read recorded request and response pairs in order, select identities and cursors, flag discontinuities, stalled or revisited requests, repeated IDs and early stops, then export a report. | Use it directly for a JSONL trace or HAR. This project calls its checks on local export metadata. PageTrace alone has no independent list of the unseen IDs in our example. |
| [CursorProof](https://github.com/0then0/cursorproof) · [guide](https://github.com/0then0/cursorproof/blob/main/docs/guide.md) | Compare traversals with an independent expected population, detect missing IDs, duplicates and ordering differences, save a reproduction and replay it offline. The project demonstrates a timestamp tie. | Use replay if you have its saved trace. Its documented boundary workflow prepares fixtures and traverses the service. We need to start with plain response files and locate tied omissions directly in a local reference. |
| [PaginationProbe](https://github.com/6t9xstar/pagination-probe#readme) | Walk an endpoint, detect repeated cursors, duplicate records, count discrepancies and sorting problems. Compare walks with different page sizes. | Useful where live traversal is appropriate. We used its published rules for comparison only. An existing folder of bodies provides no endpoint to walk. |

PageTrace 已能离线查请求衔接、游标停滞和回访、跨页重复、页码跳转与提前停止。有完整请求轨迹时，直接用它。CursorProof 能把遍历结果与独立基准比较，也能离线重放自己保存的记录。PaginationProbe 能重新遍历接口，用不同页长检查结果集。此项目只处理已经落盘的响应，复用 PageTrace 的检查函数。

## Why keep a narrow adapter / 为什么需要这个小工具

[Dify #44300](https://github.com/langgenius/dify/issues/44300) describes a page that declared the end after returning one of three conversations at the same timestamp. [Twenty #27804](https://github.com/twentyhq/twenty/issues/27804) reports missing or repeated rows within a millisecond. These reports motivated synthetic tests. We did not contact either service or reproduce their implementations.

The question is specific. If the last visible item is at a tie and no later page exists, **which absent reference rows share the part of the order used to resume?** The reviewed workflows did not document this exact comparison from a user-ordered list of plain JSON bodies and a local array, with positions in both. The added logic compares a declared sort prefix, uses the full order to distinguish peers and reports differences without exposing item values. A tied row can also be absent because a capture stopped, a filter changed or the reference was stale.

当末页只返回一个对象就声明结束时，单看两页交界无法发现其余同值对象。这里用使用者准备的同一快照基准定位缺失行，再检查它们是否与页尾的续取键并列。导出中缺少某行是可核对的差异。并列造成遗漏只是可能的解释。没有同一快照时只做局部检查。

## General tools and short scripts / 通用工具和短脚本

| First-party guide | Steps available before any custom work |
| --- | --- |
| [JSON Schema arrays](https://json-schema.org/understanding-json-schema/reference/array#uniqueness) | Validate array shape and whole-element uniqueness in one instance. Projecting by ID across files and comparing adjacent sort keys needs another step. |
| [Postman workflows](https://learning.postman.com/docs/tests-and-scripts/running-collections/building-workflows) · [response scripts](https://learning.postman.com/docs/tests-and-scripts/write-scripts/test-scripts/) | Inspect a response, carry a cursor forward, choose the next collection request and add custom assertions. A local file comparison does not need a collection run. |
| [Schemathesis stateful testing](https://schemathesis.readthedocs.io/en/stable/guides/stateful-testing/) · [checks](https://schemathesis.readthedocs.io/en/stable/reference/checks/) | Chain API operations and check responses against a contract. A custom comparison still needs the exported order, identity mapping and reference. |
| [jq manual](https://jqlang.org/manual/) | Slurp a small known set of files, group IDs or subtract lists. Use this for a one-off check. Retaining source positions and validating reference order and types takes additional logic. |

JSON Schema 可验证结构和数组元素整体唯一性。Postman 支持脚本和请求串联，Schemathesis 支持有状态操作与响应校验。只查一批已知结构的 ID 差异时，两条 jq 命令就够了。

## Reproducible comparison / 可复现对照

Run from the repository root with jq and the pinned PageTrace installed. The placeholder URL is a JSON string in a synthetic record. No request is made. The commands create one temporary file.

```sh
jq -s '[.[] | .data[]] | group_by(.id) | map(select(length > 1))' examples/continued.json examples/remaining.json
jq -s '(.[0] | map(.id)) - (.[1].data | map(.id))' examples/reference.json examples/first.json

trace_dir=$(mktemp -d)
jq -c '{v:1,request:{url:"https://sample.invalid/items",method:"GET",query:{}},response:{status:200,body:{items:.data,has_more:.more,next_cursor:.next}}}' examples/first.json > "$trace_dir/terminal.jsonl"
pagetrace check "$trace_dir/terminal.jsonl" --format json
python -I -B page_tie_witness.py examples/hidden.json
```

With jq 1.7.1-apple the first command returned `[]`, the second returned `["B","C"]`. PageTrace 0.1.0 found no violation in that single end-of-list observation and exited 0. Given the reference, Page Tie Witness located rows 2 and 3 and linked both to export position `[1,1]` as possible prefix ties. It exited 1. These inputs answer different questions.

实测范围为上述合成对照、内置样例和本项目命令行测试。其余项目只查阅一手资料。没有运行线上遍历或第三方服务。
