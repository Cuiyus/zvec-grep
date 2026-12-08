# Qwen 精确排名复现

本模板在 GitHub Actions 上使用 `7396e17a1252664e1a0b76bc137aea81266215f8` 的 zg 和该版本锁定的公开 SWE-QA、Quarry 源码。两种模型都沿用 Potion 的 1,024-token 切片预算。Qwen 输出为 1,024 维。

在有相应授权的 fork 实验分支上使用以下布局。

| 位置 | 内容 |
| --- | --- |
| `.github/workflows/retrieval-only.yml` | 本模板 `exact-qwen.yml`，利用该 fork 默认分支已登记的 workflow 文件名 |
| `benchmarks/exact-vector-20261207/repro/` | `remote-check.py`、`fetch-public.py`、`prepare.mjs`、`native.patch`、`run.py`、`linear_scan.py`、`corpus_fingerprint.py`、`validate_scores.py`、`score.mjs`、`combine.mjs` |
| `benchmarks/exact-vector-20261207/repro/potion-fingerprints/<group>.json` | 此次 Potion 运行的 31 个候选指纹，含 `paired_input_sha256` |

工作流读取 fork 的 Actions secret `QWEN_EMBEDDING_API_KEY` 和变量 `QWEN_EMBEDDING_ENDPOINT`。以 `gh workflow run retrieval-only.yml --repo <fork> --ref <实验分支>` 触发实验分支中的定义。运行结束后，`qwen-summary` 包含逐题、逐目标及汇总，九份 `exact-qwen-*` 产物保留排名和同片核查结果。

工作流先用一条短文本核实服务可达、已授权且返回 1,024 维。随后以固定 SHA 编译 CPU 版 zg，后续按源 SHA 和补丁哈希复用二进制包。先行样本取 SWE-QA 的 requests-16，验证真实建库、查询、全量向量数值及候选指纹。样本成功后再分八片执行其余 39 题，最多两片并行。Quarry 第 1 题也做全量数值核对。原生穷举结果与同索引 HNSW 前缀一起打分，按库对照 Potion 候选指纹。

单独在 Linux 准备评测语料时，先将上游 zg 检出到上述固定 SHA，指定其路径、复现脚本目录和语料输出目录，然后执行以下两步。

```bash
python3 "$KIT/fetch-public.py" --checkout "$ZG_SRC" --root "$CORPORA"
node "$KIT/prepare.mjs" "$ZG_SRC" "$CORPORA/sweqa" "$CORPORA/quarry" "$CORPORA/tasks.json"
```
