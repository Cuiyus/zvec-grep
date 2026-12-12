# Identifier filter experiment

[Results, costs and changed questions](RESULTS.md) cover all eight configurations.

This Retrieval-only comparison measures how optional native token filters affect
code search after [#508](https://github.com/zvec-ai/zvec-grep/pull/508).
The branch does not enable them by default. Use the rebuilt shared library
from the [native workflow](../../../.github/workflows/lexical-native.yml).
The published library bundled with the original CLI lacks these filter names.

## What changes

All arms use the same CLI and native library. The baseline uses the production
auto-detection in #508 with the suite's `--fts-lang zh` (Jieba) preset.
The normal CLI default tokenizer is different. Code arms explicitly set
`--fts-filter code,lowercase,...` with the following optional filters
in C, B, A order. Indexing and querying share the persisted analyzer.

| Arm | Extra filter | Example and limit |
| --- | --- | --- |
| A | `code_stem` | Keep `running` and add `run`. English Snowball only on ASCII words, changed stems of at least three letters. Skip whole names already split into parts. |
| B | `code_ngrams` | `getUserName` also emits `getuser` and `username`. Adjacent pairs and triples within a single identifier of 3–8 parts, 5–48 bytes. Omit the complete name and duplicates. |
| C | `code_compound` | `deepcopy` also emits `deep` and `copy` if that is the only two-word split in the vocabulary. Only previously unsplit 7–32 letter terms. |

[The vocabulary builder](filters.mjs) uses tracked text files in the selected
source extensions up to 1 MB. It takes up to 3,000 ASCII words of 3–16 letters
seen in two or more files, ordered by document frequency and then spelling.
The scan can include files excluded by the indexer's separate ignore policy.
It uses no questions, answers or targets. `code_compound_words` is stored
in `--fts-extra-params` as a space-separated string. Rebuild to refresh it.
All added terms count toward BM25 document length. Phrase syntax in
`query_string` remains unsupported on fields using the native `code` filter.

## Frozen questions

The original [SWE-QA20](../data/source.lock.json), [Quarry20](../expansion/data/quarry20.json)
and [AACR](../expansion/AACR.md) stay intact. Report each extension separately.

| Additional data | Selection before retrieval | Targets |
| --- | --- | --- |
| [SWE-QA30](swe/extra.json) | Original questions from `peng-weihan/SWE-QA-Bench@c13deac7`, rotating 12-row blocks across the original 11 repositories. The lock records three source exclusions. | 54 files and 106 Python definitions or tests. Definitions use CPython AST spans excluding decorators, scored by inclusive line containment like SWE-QA20. |
| [Quarry30](quarry/quarry30.json) | Test preimages from `brokkai/Quarry@d3f033b2`. Fourteen additional queries reuse 11 original snapshots. Sixteen queries cover four additional snapshots from the same repository pool. | 48 files and 158 UTF-8 byte spans. All published positives count equally, including 93 essential and 65 related units. |

[The SWE-QA preparation script](prepare-swe.py) binds annotations to Git blobs
and answer hashes. [The Quarry preparation script](prepare-quarry.py) records
the selection rule and source hashes. The independent AI review checked both
sets against sources before measuring retrieval. The SWE-QA scope text records
the state at annotation time. Broad questions such as `streamlink:1`, parallel
tests such as `astropy:0` and incomplete published positives limit coverage.
These labels have no human sign-off. Shared snapshots and multiple queries
per source task limit statistical independence.

## Scoring and comparison

Use the [standard protocol](../README.md) with the same model, query text,
public MCP arguments, native ranks, top 10, full preview, fresh index per
corpus and arm, and five calls per query in each of Hybrid, FTS and Vector.
Code uses `local/potion-code-16m-v2`. Document controls use
`local/bekko-256-int8`. BEIR20 and DuRetrieval10 deliberately receive the
same automatic settings in both arms to check isolation from code changes.

- Primary comparison is Entity Recall@10, the fraction of annotated targets
  retrieved. Hit@10 records any match. MRR@10 uses reciprocal rank of the
  first match, or zero. Average five calls per question, then average questions
  equally. Keep metric-specific denominators and exclude unavailable labels.
  AACR Q09 is a separate exact-lookup control.
- Stage coverage weights annotated targets. Its FTS candidate set precedes
  final ranking. Unknown stage observations stay unknown.
- Use every successful measured call for latency. Report median milliseconds
  with stage capture enabled. Index time includes vocabulary collection.
  Size is the apparent byte count of the complete index directory after search,
  including vector data. Runner hardware and compaction can vary across jobs.
- Incomplete or invalid runs fail the workflow. Keep the failed evidence,
  record retries, and compare only complete matching runs. No outlier trimming.

## Reproduction on GitHub Actions

Use the experiment branch on the two forks. The workflows are restricted to
`Cuiyus/zvec-grep` and branch `dev/fts-lexical-508`. No default branch changes
or publication of a package are needed.

1. [Check source labels](../../../.github/workflows/lexical-inputs.yml) on
   changes under this directory. The lock files are inputs, so no regeneration
   during retrieval is needed.
2. The [CLI build](../../../.github/workflows/lexical-cli.yml) packages the
   Rust candidate. The native workflow checks out the pinned `Cuiyus/zvec`
   revision, builds the C API and runs the three focused CTest targets.
3. The [comparison workflow](../../../.github/workflows/lexical-bench.yml)
   pins both build runs and commits. When artifacts expire, rerun the builds,
   update the run IDs and corresponding SHAs, clear `PAIRS_WITH` and push
   the workflow file. Set `PAIRS_WITH` to the resulting comparison run ID
   and push again for AB, AC and BC using the very same binary tarball.
   It verifies the package and library, checks the dynamic link, and runs
   the suite commands in the `Run Retrieval-only` step. The extra suites
   enter through [run.mjs](run.mjs). No remote model credentials are used.
4. Obtain per-question JSON with
   `gh run download RUN_ID -R Cuiyus/zvec-grep -n all-scores -D scores`
   within 30 days. For original responses, effective settings and stage traces
   use `-n evidence-SUITE-VARIANT-ATTEMPT` within 14 days. Check the run's
   artifact digests and `lexical-package/SHA256SUMS` before reuse.
5. The [evidence audit](../../../.github/workflows/lexical-audit.yml) pins both
   comparison runs and the tarball SHA-256. Update all three for new runs.
   Its `paired-tables` artifact contains effective settings, suite and query
   scores, and per-repetition differences in FTS entity coverage.
