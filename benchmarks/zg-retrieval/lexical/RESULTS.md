# FTS code filters after #508

**Keep the three filters opt-in.** On 97 scored SWE-QA and Quarry questions,
enabling all three gave the highest FTS Entity Recall@10 (52.13% → 55.71%).
That gain came mostly from changing the order of existing candidates.
Hybrid moved less (55.45% → 56.10%). The index grew 11.21%, and recall fell
on the six AACR questions. These results apply to the Retrieval-only Jieba
configuration. The default CLI tokenizer and default filters are unchanged.

## What moved into the first ten

Of 459 annotated question–entity pairs, 448 were searchable in both runs.
With ABC, FTS found 24 additional candidates and lost eight (351 → 367).
**Only one of the 24 new candidates reached the first ten.** Another 26
targets already in the baseline candidate set entered the first ten, and
26 dropped out. All these changes repeated across the five calls.

- **New candidate.** For [`pylint:14`](../data/queries.jsonl), the query says
  “deep copying”. Only arms with C surfaced
  [`Invalid.__deepcopy__`](https://github.com/pylint-dev/pylint/blob/44740e5e5cdd2b80321a4f0ed4254213d058b9f6/tests/functional/u/unexpected_special_method_signature.py#L23-L24)
  in the first ten. Coverage moved from 1/3 to 2/3.
- **Already recalled.** For [Quarry `59b3f72a…::q1`](../expansion/data/quarry20.json),
  a query about `getActiveCell` and `setActiveCell` reached four methods in
  `SelectionRecord.java` including `setActiveCellRow`. A and B each moved
  all four into the first ten on their own. For `sympy:26`, all arms with A
  hit both array definitions. For `conan:39`, those same arms lost the
  only labeled update test.
- **Regression.** On [Vue `a1b10a21…::q2`](quarry/quarry30.json), about
  `ontextentity` and `onattribentity` source offsets, the baseline hit 11 of
  18 entities. A and C each hit 12 alone. AC and ABC hit only two. The
  dropped targets were still candidates.

The main score weights questions equally. ABC improved 16 questions and
regressed nine. Seven gained their first hit and three lost their last hit.
Weighting each target equally gives a smaller gain, 214/459 → 215/459.
As a post-run diagnostic, the 51 questions with 1–3 targets gained eight
hits, the 35 with 4–9 gained one, and the 11 with 10 or more lost eight.
This sensitivity to task composition and the shared snapshots limit
generalization. No query was selected or removed based on search results.

## Results

[Protocol, inputs and reproduction](README.md) · A adds English stems, B
adds adjacent identifier pairs and triples, C splits unambiguous lowercase
compounds. Every arm keeps the original terms. No query rewriting, score
weights, fusion logic or ranker changes. All quality entries are percentages
at rank 10. The first table uses Entity targets except in the last column.

| Arm | FTS Hit | Recall | MRR | Hybrid Hit | Recall | MRR | FTS File Recall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| #508 | 77.32 | 52.13 | 59.00 | 79.38 | 55.45 | 58.51 | 77.48 |
| A | 80.41 | 53.75 | 59.80 | 79.38 | 56.53 | 59.18 | 80.27 |
| B | 77.32 | 52.61 | 60.45 | 78.35 | 56.22 | 59.22 | 76.62 |
| C | 77.32 | 52.33 | 58.44 | 80.41 | 56.54 | 59.79 | 78.05 |
| AB | 80.41 | 52.76 | 60.09 | 79.38 | 55.85 | 59.38 | 79.55 |
| AC | 82.47 | 54.70 | 60.94 | 79.38 | 55.87 | 58.34 | 80.61 |
| BC | 77.32 | 51.87 | 59.86 | 78.35 | 56.42 | 59.64 | 78.05 |
| ABC | 81.44 | 55.71 | 61.45 | 81.44 | 56.10 | 58.81 | 80.92 |

### FTS Entity Recall@10

SWE-QA ran all 50 questions. The original `django:32`, `streamlink:14` and
`streamlink:43` lack resolved labels and have no score. Quarry ran all 50.
The first four columns determine the 97-question aggregate. AACR is separate.

| Arm | SWE orig. 17 | SWE new 30 | Quarry orig. 20 | Quarry new 30 | Orig. 37 | New 60 | AACR 6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| #508 | 49.75 | 51.72 | 54.59 | 52.26 | 52.37 | 51.99 | 33.33 |
| A | 43.41 | 58.44 | 57.25 | 52.59 | 50.89 | 55.52 | 33.33 |
| B | 48.77 | 51.72 | 60.22 | 50.59 | 54.96 | 51.16 | 33.33 |
| C | 41.86 | 55.83 | 53.04 | 54.28 | 47.90 | 55.06 | 25.00 |
| AB | 42.68 | 56.78 | 57.09 | 51.57 | 50.47 | 54.17 | 33.33 |
| AC | 49.96 | 57.44 | 58.32 | 52.24 | 54.48 | 54.84 | 33.33 |
| BC | 42.84 | 54.72 | 58.04 | 50.02 | 51.06 | 52.37 | 25.00 |
| ABC | 49.22 | 59.56 | 60.66 | 52.24 | 55.41 | 55.90 | 29.17 |

### Hybrid Entity Recall@10

| Arm | SWE orig. | SWE new | Quarry orig. | Quarry new | AACR |
| --- | ---: | ---: | ---: | ---: | ---: |
| #508 | 55.31 | 60.86 | 48.08 | 55.03 | 37.50 |
| A | 59.44 | 62.08 | 47.71 | 55.22 | 33.33 |
| B | 58.25 | 59.19 | 46.83 | 58.37 | 37.50 |
| C | 59.76 | 60.97 | 49.87 | 54.74 | 37.50 |
| AB | 56.29 | 61.67 | 47.00 | 55.68 | 33.33 |
| AC | 60.42 | 62.33 | 46.05 | 53.37 | 33.33 |
| BC | 59.76 | 62.08 | 47.90 | 54.56 | 37.50 |
| ABC | 61.49 | 62.33 | 48.79 | 51.70 | 33.33 |

Vector Entity Recall@10 stayed unchanged per question. AACR's exact-lookup
control Q09 retained 100% FTS and Hybrid recall. On the semantic AACR set
the FTS loss with ABC came from Q03 (`TextColumn` time formatting), 3/4 → 2/4.
BEIR20 and DuRetrieval10 kept document settings in both runs. Their FTS File
Recall@10 stayed at 71.04% and 56.13% respectively, using all original qrels.
These controls check isolation only.

### Candidate coverage and cost

Counts below are for the same 459 targets. The first column of counts compares
per-question FTS recall with #508. Size and seconds sum all 57 fresh indexes
for the four SWE-QA and Quarry suites, including repeated snapshots. Latencies
use all 500 measured calls per mode, including the three unscored questions.
Different GitHub runners, disk compaction and stage tracing limit timing
comparisons. The size includes vector and other index data.

| Arm | Better / tied / worse | FTS candidates | In final 10 | Index MiB | Size Δ | Index s | FTS p50 ms | Hybrid p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| #508 | 0 / 97 / 0 | 351 | 214 | 3964.8 | 0.00% | 734 | 22.7 | 31.2 |
| A | 15 / 73 / 9 | 362 | 219 | 4163.7 | 5.02% | 786 | 23.3 | 34.0 |
| B | 3 / 92 / 2 | 351 | 208 | 4086.3 | 3.07% | 671 | 21.7 | 27.9 |
| C | 10 / 77 / 10 | 350 | 208 | 3997.0 | 0.81% | 750 | 26.4 | 32.9 |
| AB | 13 / 72 / 12 | 366 | 207 | 4368.4 | 10.18% | 747 | 22.3 | 29.1 |
| AC | 17 / 70 / 10 | 364 | 215 | 4189.8 | 5.68% | 843 | 24.8 | 32.5 |
| BC | 9 / 77 / 11 | 349 | 188 | 4127.8 | 4.11% | 654 | 21.3 | 28.5 |
| ABC | 16 / 72 / 9 | 367 | 215 | 4409.4 | 11.21% | 799 | 23.1 | 30.5 |

A alone had the most covered targets (219) with a 5.02% larger index. AC had
the highest FTS question hit rate (82.47%). ABC had the highest mean FTS
recall and MRR but lost ground in Hybrid on new Quarry questions. Select a
configuration by the intended workload and rebuild its index.

<details>
<summary>All 25 questions with changed FTS Entity Recall@10 under ABC</summary>

Entries count covered entities in the first ten. Quarry IDs use the source
prefix and question suffix. The other 72 questions had unchanged recall for
ABC. The paired artifact includes every question for every arm.

| Suite | Task | Targets | #508 | A | B | C | AB | AC | BC | ABC |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| sweqa | `sympy:26` | 2 | 0 | 2 | 0 | 0 | 2 | 2 | 0 | 2 |
| quarry | `59b3f72a…::q1` | 4 | 0 | 4 | 4 | 0 | 4 | 4 | 4 | 4 |
| sweqa30 | `conan:0` | 3 | 0 | 2 | 0 | 0 | 2 | 2 | 0 | 2 |
| sweqa | `astropy:38` | 2 | 0 | 1 | 0 | 0 | 1 | 1 | 0 | 1 |
| sweqa30 | `sqlfluff:24` | 2 | 1 | 2 | 1 | 2 | 2 | 2 | 2 | 2 |
| quarry | `0baf16ea…::q1` | 2 | 1 | 0 | 1 | 2 | 0 | 1 | 2 | 2 |
| quarry30 | `7676e455…::q3` | 2 | 1 | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| sweqa30 | `requests:24` | 5 | 2 | 3 | 2 | 4 | 4 | 4 | 4 | 4 |
| sweqa | `pylint:14` | 3 | 1 | 1 | 1 | 2 | 1 | 2 | 2 | 2 |
| sweqa30 | `astropy:0` | 3 | 0 | 1 | 0 | 1 | 1 | 1 | 1 | 1 |
| sweqa30 | `requests:36` | 4 | 2 | 3 | 2 | 2 | 3 | 3 | 2 | 3 |
| quarry30 | `2473eb08…::q3` | 4 | 0 | 0 | 0 | 1 | 1 | 1 | 1 | 1 |
| sweqa30 | `streamlink:12` | 5 | 0 | 1 | 0 | 0 | 1 | 1 | 0 | 1 |
| sweqa | `requests:16` | 6 | 5 | 6 | 5 | 5 | 6 | 6 | 5 | 6 |
| quarry30 | `fbec70b8…::q2` | 7 | 6 | 7 | 6 | 6 | 7 | 7 | 6 | 7 |
| sweqa | `matplotlib:37` | 11 | 1 | 1 | 1 | 1 | 1 | 2 | 1 | 2 |
| sweqa | `reflex:6` | 8 | 8 | 8 | 8 | 5 | 7 | 8 | 5 | 7 |
| sweqa | `xarray:46` | 6 | 1 | 0 | 1 | 0 | 0 | 0 | 1 | 0 |
| sweqa | `xarray:32` | 9 | 3 | 2 | 3 | 3 | 2 | 1 | 3 | 1 |
| quarry | `13749191…::q1` | 7 | 3 | 3 | 3 | 1 | 3 | 1 | 1 | 1 |
| sweqa | `sqlfluff:2` | 6 | 2 | 0 | 2 | 2 | 0 | 0 | 2 | 0 |
| sweqa | `sympy:38` | 3 | 2 | 1 | 2 | 2 | 1 | 1 | 2 | 1 |
| quarry30 | `fbec70b8…::q4` | 5 | 5 | 2 | 5 | 4 | 2 | 3 | 4 | 3 |
| quarry30 | `a1b10a21…::q2` | 18 | 11 | 12 | 11 | 12 | 2 | 2 | 1 | 2 |
| sweqa | `conan:39` | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 1 | 0 |

</details>

## Trying a filter

Use the experiment's Linux x86-64 package and a fresh code checkout.
For A, the index arguments are
`--fts-lang zh --fts-filter code,lowercase,code_stem`. For ABC, the
benchmark uses `code,lowercase,code_compound,code_ngrams,code_stem`.
Generate `--fts-extra-params` from the checkout using
[`lexicalArguments`](filters.mjs) and the same extension set passed to
index selection. The [SWE-QA runner](../engines/zg/run.mjs) and
[pilot runner](../expansion/run.mjs) do this when
`ZG_LEXICAL_VARIANT=ABC` is set. This variable only controls benchmark
runners. The CLI itself uses the explicit flags. Existing indexes require
a rebuild if their analyzer changes.

## Run record

2026-12-12, GitHub Actions, Ubuntu 24.04. All arms used the same native library
built from [Cuiyus/zvec at d06d8cf6](https://github.com/Cuiyus/zvec/commit/d06d8cf68e1b897929d5be1ab83a201be1e7bc9a)
on upstream `3a748b9a`. The [Rust CLI](https://github.com/Cuiyus/zvec-grep/actions/runs/48934463247) at `d1e5f7f3` has the
same Rust sources as upstream `8391b0d8` (#508). The
[native build](https://github.com/Cuiyus/zvec-grep/actions/runs/48934634446) passed all three focused CTest targets.
[Input checks](https://github.com/Cuiyus/zvec-grep/actions/runs/48937045321) verified the additional locked sources.
Code-location labels are development diagnostics without human sign-off.

| Run | Evidence | SHA-256 |
| --- | --- | --- |
| [Single rules, ABC and controls](https://github.com/Cuiyus/zvec-grep/actions/runs/48935249128) | `all-scores` ZIP | `dd24bcb1c593a6b60f25f6000f1597f5e62ad31d69a804699ae67556362ad745` |
| [Pairwise combinations](https://github.com/Cuiyus/zvec-grep/actions/runs/48936880935) | `all-scores` ZIP | `c63d4d40d19ef506c50b13e80ee517a5a142721216e360842e5d835e909cc8a5` |
| [Verified paired tables](https://github.com/Cuiyus/zvec-grep/actions/runs/48937045300) | `paired-tables` ZIP | `c0c8734c94a121f86d0637852c678577e9d159d3b36c1230bca74b131cb4374f` |

The audit matched all 44 suite runs to the same `candidate.tgz` (SHA-256
`b39d33bbf97dc149d8b88c59620909df85d74ebc4d10a6d9e718bfb295377ff1`)
and checked 502 recorded workspace settings. The package is in the first
run's `lexical-package` artifact. Its Linux library has SHA-256
`7943f264808f920a46a8f2aa4b21d01c4fcfeb1565cd1762ee8f0b9b96438e21`.
