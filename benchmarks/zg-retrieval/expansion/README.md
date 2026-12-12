# Retrieval-only pilot suites

These pilots use the Rust public MCP search route. They run independently of
the frozen SWE-QA20 suite and report File metrics and diagnostic Entity metrics.

`config.mjs` is the editable registry for pilot suite metadata: lock filename,
expected query count, embedding model, gold projection, report labels, optional
breakdown, and index timeout. PR comparison titles come from its
`report.comparison` field. Quarry's indexed language extensions live there
too. Original queries, relevance labels, corpus revisions, and source hashes
remain in the pinned `data/*.json` files. Adding a pilot still requires a
corpus preparation adapter and its own CI job; the registry keeps the shared
runner and combined report free of repeated suite-specific constants.

- **BEIR test:** the original ten SciFact claims, plus four NFCorpus questions,
  three ArguAna arguments and three FiQA questions. Each dataset uses its full
  corpus and original test qrels. Source revisions, Parquet hashes, qrels hashes
  and full-corpus content digests are pinned in `data/beir20.json`. SciFact
  keeps its original ten-query selection and document format. The other ten
  queries are recorded verbatim; positive NFCorpus grades remain in the lock,
  while the existing binary file metrics treat any positive grade as relevant.
  For ArguAna, each query's own document is removed before indexing, following
  the source dataset's self-match exclusion rule.
- **Quarry preimage:** the original ten quic-go queries plus one original query
  from each of ten additional repositories: ipython, litestar, wasmer, boa,
  webpack, Vue, Apache POI, StyleCopAnalyzers, s2n-tls and OPA. The twenty
  tasks span Go, Python, Rust, JavaScript, TypeScript, Java, C# and C. Each
  exact preimage revision is indexed separately. Original `positive_units`
  remain in `data/quarry20.json`. The reviewed projection below also covers
  declarations, comments and the call site that constructs an error.
- **DuRetrieval / Chinese web search dev:** ten original Chinese queries sampled
  at equal positions in the sorted dev-query IDs. All 100,001 passages in the
  pinned [C-MTEB DuRetrieval](https://huggingface.co/datasets/C-MTEB/DuRetrieval)
  corpus subset are indexed, one unchanged passage per Markdown file. The
  published [dev qrels](https://huggingface.co/datasets/C-MTEB/DuRetrieval-qrels)
  determine relevant passage IDs. Source revisions and Parquet SHA-256 hashes
  are frozen in `data/duretrieval10.json`; preparation verifies the original
  queries, qrels and target IDs. This is a ten-query pilot on the C-MTEB corpus
  subset, not a score on DuReader's original full 8.09-million-passage corpus.

- **AACR search traces:** seven queries from four pinned PRs: six semantic
  diagnostics and one exact-lookup control reported separately. See
  [inputs, source-review scope and reproduction](AACR.md).

Each suite uses its own specified embedding model. The MCP requests use the
same fixed mode order (hybrid, fts, vector), explicit `preview: "full"`,
`limit: 10`, no agent, and five calls per query; all five results supply quality and stability, while the fifth
supplies output size. Results
include Hit@1/5/10, Recall@1/5/10, MRR@10 and nDCG@10 at both levels.
Reports also include ordered Top-10 stability, mean public output, and mean
and median call latency. Each query/mode
first averages its five call-level quality scores. Native result ranks are retained and repeat chunks
consume ranks. BEIR and Quarry now have twenty queries each, with the original
ten retained. The per-dataset and per-language rows show completed/planned
coverage and the same metrics as the overall pilot row; they do not change the
existing per-query average. SWE-QA20 uses a repository macro average for its
overall nDCG, while these pilots use a query average. Absolute scores across
suites do not share a corpus or relevance definition.

Indexed Entity and Fragment totals sum the independently built corpus indexes:
six for BEIR, one for DuRetrieval, twenty for Quarry and four for AACR. Shared content across
separate indexes is counted in each index; modes and repeated calls do not
multiply counts. The JSON retains each index's counts. Missing counts remain
N/A, including Fragment counts from older candidates that did not expose them.
Counts come from explicit `zg --status --debug` calls before and after each
index's retrieval batch, outside search timing. Each call reads the counts once;
ordinary status, MCP status, and search freshness checks do not scan Fragments.
The same response supplies the indexed model's input-token limit and normal/dense
Fragment budgets. These are configured budgets in UTF-16 units before metadata
allowance, not measured token use. Missing fields in older versions are N/A;
see the [reporting rules](../README.md) for details.

Full preview displays each retrieved Entity's complete content; short preview
displays excerpts. Preserve earlier default-short artifacts and use their
matching scorer for review.

The five code/text suites use the same public response parser. It tolerates one empty
trailing source line immediately after a result's public range, matching the
Rust MCP presentation of files ending in a newline. Nonempty or further
out-of-range source lines are still rejected.

After one shared Rust package build, SWE-QA20, BEIR, DuRetrieval, Quarry and AACR
run alongside the [complete ViDoRe v3 HR PDF suite](../pdf/hr/README.md)
in six parallel suite jobs. BEIR, DuRetrieval and PDF use
`local/bekko-256-int8`; the three code suites use
`local/potion-code-16m-v2`. These configured models are the default `local`
workflow choice. The optional `remote` choice overrides all six suites with
`qwen/qwen3.7-text-embedding` without changing the pinned dataset files. Each
job publishes its own aggregate metrics and
per-question results, including failed questions. The final `Retrieval results`
job publishes one page with all six suite sections, even if a suite fails.

BEIR and DuRetrieval's Parquet readers are pinned in separate requirements
files and installed only in their CI jobs. A local run needs the corresponding
dependency before invoking `expansion/run.mjs`. Downloaded source data and
materialized corpus files are run-local inputs; only hashes and selected
original query/qrel records are checked in.

## Gold and scoring

All four pilots support the opt-in [Gold stage diagnostic](../README.md#gold-coverage-by-retrieval-stage).
Add `--gold-stages` to the local `expansion/run.mjs` command with `--suite beir`,
`--suite duretrieval`, `--suite quarry`, or `--suite aacr`.
The shared runner receives captures through MCP response metadata and matches
them against each suite's verified File and Entity targets. New suites reuse
this path after preparing their corpus and Gold; ZG has no suite-specific
capture or scoring rules.

| Suite | File Gold | Entity Gold |
| --- | --- | --- |
| BEIR | Original positive document qrels | Original SciFact evidence sentences where available, LLM-annotated evidence spans for NFCorpus and FiQA, and the paired ArguAna argument body |
| DuRetrieval | Original positive passage qrels and one reviewed addition | Verified answer spans in the pinned passages |
| Quarry | Unique paths of reviewed units | Verified source ranges on the pinned preimage |
| AACR | Sixteen semantic File targets; Q09 control separate | Twenty-three semantic Entity targets; Q09 is one separate two-span control target |

AACR is scored with the same File and Entity rules as the other suites. Its
six semantic queries feed the aggregate means; the Q09 exact-lookup control is
excluded from them and reported separately.

ZG's [Gold manifests](gold/) are assembled, annotated, and checked with LLM
assistance against the pinned data above. Entity scores are diagnostic, not
independently human-validated results.

The manifests record original labels, source file and span checksums, and
`unresolved` reasons for targets that cannot be established. Source locks bind
the query, original labels and corpus version. This section defines annotation
rules; manifest hashes and Git commits identify each generated Gold version.
Unresolved targets do not enter Entity scoring. A case without any established
Entity target remains unscored.

Each suite starts with `gold/<suite>.json`. Each correction file records
its reasons and pins the preceding version by SHA-256. The runner verifies
the original and revised source ranges before indexing. Reports retain both
identities. Review notes and source licenses remain separate.

| Correction | Decision and scope |
| --- | --- |
| [Quarry v2](gold/corrections-quarry-v2.json) | Add API evidence for #2 and #3. For #15 replace the entry error with the `ModuleNotFoundError` constructor and its call in `Compilation.js`. Exclude #5 and #19 from reviewed quality and stage means. The pinned loop assumes 0-RTT and the receiver reads a length without checking for zero. |
| [Quarry v3](gold/corrections-quarry-v3.json) | For #2 add the stored callback type at [`client.dialer`](https://github.com/quic-go/quic-go/blob/63c9272bf419e7bf47b579c80cf6353cbb7243c0/http3/client.go#L40). For #3 score only the [`RoundTripper`](https://github.com/quic-go/quic-go/blob/d4293fb274084bc8fda54d39941c1856cf00d3ed/http3/roundtrip.go#L22-L23) and [`Dial`](https://github.com/quic-go/quic-go/blob/d4293fb274084bc8fda54d39941c1856cf00d3ed/http3/roundtrip.go#L49-L52) API comments and declarations. The seven implementation functions remain in the published results. |
| [DuRetrieval v2](gold/corrections-duretrieval-v2.json) | Retain all published File positives. Passage `a2635150…` does not name the school, so its address is unresolved for Entity scoring. Add passage `1daf2905…` to both levels because it defines both damage terms. This targeted addition came from saved results and requires independent owner review. |

The same calls supply the published and reviewed results. The published column
uses the original labels and legacy suffix matching. The reviewed column uses
exact paths, revised labels and the exclusions above. Completion, latency and
stability cover all queries. The difference between columns measures the effect
of the scoring changes. Use identical rules on both sides of a version comparison.

For the two revised DuRetrieval questions, review pooled the top ten passages
from all three modes and five repetitions at `e676a45c`. After deduplication,
23 school passages and 20 game passages were checked with mode, rank and IDs
hidden. Only `1daf2905…` supplied a missing direct answer in this pool.
The address passage came from the original labels outside this pool.
This AI review covered neither the full corpus nor independent human judgment.

BEIR writes a title and a blank line before the body. DuRetrieval writes the
unchanged passage. The runner checks these materialized bytes before indexing.
Gold and reports stay outside the searchable corpus.

File Recall uses the selected projection's unique paths. Entity Recall uses
the verified targets. Known gaps remain in `unresolved`. The labels do not
cover every possible answer in the corpus.

BEIR has 22 verified Entity targets. The cited abstracts for SciFact claims
`1`, `268`, `552`, `702`, `830` and `975` do not establish the stated
claim-specific evidence. These cases still count for File and are unscored at
Entity level. DuRetrieval has 48 verified answer ranges. All ten questions have
Entity Gold. Quarry keeps all 107 published functions in the original manifest.
Quarry v3 has 105 ranges, of which 102 enter the 18-query mean. Historical
v2 reports keep their 111 ranges (108 eligible). Compare runs using the
same Gold version and checksum.

SciFact preserves every original evidence group: claim `436` accepts sentence
`1` or `2`; `1274` accepts both `4` and `5`, or `7`. Claim `137` requires `7`
and `9`, without requiring sentence `8`. These are zero-based source sentence
indices, following the [official evidence rules](https://github.com/allenai/scifact/blob/master/doc/evaluation.md).
Each document is one target. Complete any one group within the first K results;
each member span must be fully contained in a returned Entity. The target's
first-hit rank is the position completing its earliest group, and multiple
complete alternatives still earn one target's credit.

Each Gold span must be fully contained in one result from the same file.
The runner aligns full MCP results to the verified source because the
text header gives line numbers without columns. This distinguishes different
chunks on the same line. Scores use the resulting byte coordinates. An
ambiguous range remains unknown when it could affect a metric. Repeating a
target does not add credit. Partial pieces of one span cannot be combined
across results; separate spans in an evidence group can. See the
[matching rules](../../docs/benchmark-gold-authoring-and-matching.md) for
ranking, aggregation and missing evidence.

Pilot report schema 4 uses scoring version 3. It saves source coordinates
and output bytes for each successful call. Scoring retains the complete
evidence groups introduced in version 2. Single-run validation
still accepts schema 2 and 3 with their original rules. For paired comparisons,
rescore both sides from saved full responses and pinned source or rerun both.
Record which method produced the scores. An old ranking alone cannot establish
the byte coordinates for newly added evidence.
