# Page Tie Witness · 离线核对 JSON 分页

[English](README.md) · [先前工作和可复现对照](PRIOR_ART.md) · [MITNC-1.0 许可证](LICENSE)

**页尾还有哪些同值对象没出现在导出里？** 按清单顺序检查已导出的 JSON 文件。若有同一快照的独立基准，还能定位缺失对象在基准里的行号。

例如，第一页只有 A，时间为 09:00，文件标记已经结束。基准中同一时刻还有 B 和 C。报告会指出基准第 2、3 行在导出里缺失，且都与第 1 页第 1 行时间相同。如果系统只按时间严格续取，可能跳过它们。仅凭这些文件无法确定原因。

## 快速开始

使用 Python 3.11 或更高版本、pip 和 POSIX shell，在源码目录运行以下命令。示例均为合成数据。检查命令只读本地文件，结果写入标准输出，不访问目标接口，不执行清单里的命令。

### 1. 查看帮助并准备依赖

安装依赖前即可查看帮助。

```sh
python3 -I -B page_tie_witness.py --help
```

**已有离线依赖包**时，把 `wheelhouse/` 放在 `requirements.txt` 旁边，确认该目录下直接存放着 `.whl` 文件，然后跳到第 2 步。

**只有源码**时，先在能联网的机器上进入 `requirements.txt` 所在目录，运行一次下列下载命令。把生成的整个 `wheelhouse/` 目录复制到离线机器的 `requirements.txt` 旁边。

```sh
python3 -m pip download --only-binary=:all: --require-hashes -r requirements.txt -d wheelhouse
```

### 2. 离线安装并检查第一份清单

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links wheelhouse --only-binary=:all: --require-hashes -r requirements.txt
python -I -B page_tie_witness.py examples/complete.json
```

应看到 2 页、3 个不同的 ID，观察结果和风险均为 0。新开终端后，回到源码目录执行 `. .venv/bin/activate` 即可重新启用环境。

### 3. 试查同值遗漏和游标回环

任选一条单独执行。两条命令都预期返回 **1**。启用 `set -e` 的脚本可能因此提前退出。

```sh
python -I -B page_tie_witness.py examples/hidden.json
python -I -B page_tie_witness.py examples/loop.json --json
```

| 清单 | 预期结果 | 退出码 |
| --- | --- | --- |
| [complete](examples/complete.json) | 两页共三个不同 ID。时间和 ID 组合可以区分页尾与下一页首行。 | 0 |
| [hidden](examples/hidden.json) | 基准有两行未出现在导出中，两行都与末页最后一行时间相同。 | 1 |
| [loop](examples/loop.json) | 请求回到旧游标，缺第 2 页，ID 重复，页边界有并列。 | 1 |

运行全部测试可用 `python -I -B -m unittest discover -s tests -v`。

## 如何配置

命令行接收的是**清单文件**。清单按采集顺序列出各页文件，并说明从哪里读取数据。把下面的 UTF-8 JSON 保存为 `examples/custom.json`，和 [complete](examples/complete.json) 引用的两页放在一起。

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

执行 `python -I -B page_tie_witness.py examples/custom.json`。`resume_prefix` 设为 1，假设系统仅按时间严格续取。虽然三个 ID 都齐全，`[1, 1]` 和 `[2, 1]` 的时间相同，仍会提示跨页并列风险 `SPLIT_TIE`，退出码为 1。

检查自己的导出时，先填 `pages`、`items`、`id` 和 `order`，再按实际记录补充可选字段。无论从哪里启动命令，清单里的相对路径都从清单所在目录算起。

| 字段 | 用法 |
| --- | --- |
| `pages` | 必填。按实际顺序列出成功导出的各页，允许重复引用文件。路径相对于清单所在目录，只接受其下的普通 `.json` 文件。各项字段须一致。 |
| `items`、`id` | 必填。使用 JSON Pointer 定位对象数组和每个对象内的 ID。根数组用空字符串。ID 可为整数或非空字符串，数字 5 与字符串 "5" 分开计算。 |
| `order` | 必填。每项由对象内的字段路径和升序 `asc` 或降序 `desc` 组成。每列须统一使用整数或字符串。字符串按 Unicode 码点比较。时间请先统一时区、精度和格式。路径中的斜线写作 `~1`，波浪号写作 `~0`。 |
| `resume_prefix` | 假设严格续取时采用前几个排序字段，默认采用全部字段。工具不会解码游标。 |
| `reference` | 可选。独立的对象数组文件，ID 唯一，按完整排序规则排列。使用者需确保筛选条件和快照相同。 |
| `number`、`page_range` | 可在清单顶层设置页码路径，也可在每个页面条目中给出非负整数页码，二选一。默认只查最小和最大已见页码之间的空缺。可用 `[0,9]` 这样的闭区间声明预期起止页。 |
| `cursor`、`next`、`more` | 可在每个页面条目中提供当次请求游标。顶层 `next` 和 `more` 分别指向响应中的下一游标和布尔型继续标记。游标为非空字符串或代表无游标的 `null`。没有记录的来源请整项省略。配置了路径就必须能取到值。 |

## 查看和保存报告

默认文本分别显示前 10 条观察结果和前 10 条风险。有省略时，该组按代码统计的数量涵盖全部记录。用 `--all` 查看完整文本，或用 `--json` 获取完整 JSON 供脚本处理，两者不能同时使用。`summary.reference_items` 为 `null` 表示没有评估数据完整性。

| 退出码 | 下一步 |
| --- | --- |
| 0 | 已启用的检查没有发现问题。留意哪些检查被跳过。 |
| 1 | 查看报告。只有风险时也会返回 1。 |
| 2 | 根据标准错误提示检查参数、安装环境或输入。JSON 语法错误会标出行号和列号。`page 2 row 1 order 2` 指清单第 2 页、第 1 个对象的第 2 个排序字段。 |
| 130 | 键盘中断，丢弃未完成的输出。 |
| 141 | 接收输出的程序提前关闭了管道。去掉该管道重新运行，以获取完整报告。 |

重定向标准输出时请使用新文件。若指定了输入文件或已有报告，shell 可能在检查开始前就清空它。只保留退出码为 0 或 1 的完整报告，截断的输出请丢弃。

## 如何解读结果

- **观察结果** `observations` 表示可以从文件核对的事实。位置 `[页序, 行号]` 从 1 开始。页序按清单计算，`numbers` 才是声明的页码。`PAGE_NUMBER_JUMP` 表示当前跳号，`ABSENT_PAGE_RANGE` 会扣除后来补齐的页码。重复 ID 也可能源自有意重叠。
- **风险** `risks` 表示可能的解释。`SPLIT_TIE` 比较连续非空页的末行与首行。`MISSING_TIED_PEER` 把未出现的基准行关联到完整排序键相同的页尾，或同一续取键下最接近的前一个页尾。完整键相同的多个页尾取最早出现者。`full_order_separates` 只说明完整排序键能否区分这一对对象。
- **游标** 只按记录值比较。重复发出的下一游标只提示风险。如果响应给出了不同的下一游标，但后续请求仍沿用旧游标，可能同时报告停滞 `CURSOR_STALLED` 和交接不符 `CURSOR_CONTINUATION_MISMATCH`。每个请求游标的连续停滞报告一次。折叠连续相同的请求后，报告第一处较长的回环。有限记录无法证明会无限循环。

请使用可信、静态且能放入内存的本地文件。报告输出位置、数量和配置为页码的数字。ID、排序字段和游标原值不会以这些字段的名义输出，分享前请确认页码路径。无效 JSON、重名键、缺少配置字段或基准不符合约定时会拒绝检查。

[PageTrace 0.1.0](https://github.com/Corner324/PageTrace) 提供页码跳转、跨页 ID 重复、游标停滞、回环和结束信号检查。适配器逐行核对 ID 的类型、值和位置，逐页比较响应给出的下一游标与后续请求实际使用的游标。它将声明为成功导出的页面标为可检查，不推断 HTTP 状态。[python-jsonpath](https://pypi.org/project/python-jsonpath/) 提供路径解析。使用了 PageTrace 的 Python 数据模型，依赖版本和哈希已固定。


### Markdown 报告与排他输出文件

加 `--markdown` 输出完整 Markdown 报告（与 `--json`、`--all` 互斥）；加 `--output 新文件` 可把报告以 `0600` 权限排他写入新文件而不写 stdout，绝不覆盖已有文件或符号链接，且只有审计成功后才创建文件。`--version` 只输出版本号并退出。输入须为不超过 32 MiB 的普通非链接 `.json` 文件。
