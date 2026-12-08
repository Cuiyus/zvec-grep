import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [manifestPath, checkout, input, output] = process.argv.slice(2);
assert(output, "Usage: node fts-score.mjs TASKS_JSON ZG_CHECKOUT FTS_RAW_DIR FTS_ANALYSIS_DIR");
const cutoffs = [10, 50, 100, 200];
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const manifestBytes = await readFile(manifestPath);
const manifest = JSON.parse(manifestBytes);
const tasks = manifest.tasks;
assert.equal(manifest.sweqa_file_labels, "accepted-files");
assert.equal(tasks.length, 40);
assert.equal(new Set(tasks.map((t) => t.key)).size, tasks.length);
assert.equal(new Set(tasks.map((t) => t.group)).size, 31);
const benchmark = resolve(checkout, "benchmarks/zg-retrieval");
for (const [file, digest] of Object.entries(manifest.source_hashes)) {
  assert.equal(hash(await readFile(join(benchmark, file))), digest, file);
}
const { entityMatch, scoreQaRetrieval } = await import(pathToFileURL(join(benchmark, "metrics/entities.mjs")));
const { relativePath } = await import(pathToFileURL(join(benchmark, "core/response.mjs")));

function validateRows(rows, task, limit, exhausted) {
  assert.ok(Array.isArray(rows) && rows.length <= limit, task.key);
  if (rows.length < limit) assert.equal(exhausted, true, task.key + ": incomplete prefix");
  const documents = new Set();
  const entities = new Map();
  for (const [i, row] of rows.entries()) {
    assert.equal(row.rank, i + 1);
    assert.ok(relativePath(row.path), task.key);
    assert.ok(row.document_id && !documents.has(row.document_id), task.key + ": duplicate or missing fragment");
    documents.add(row.document_id);
    assert.ok(row.entity_id, task.key);
    assert.ok(Number.isFinite(row.score), task.key);
    assert.ok(!i || rows[i - 1].score >= row.score, task.key + ": score order");
    if (i && rows[i - 1].score === row.score) assert.ok(rows[i - 1].document_id < row.document_id);
    assert.ok(Number.isSafeInteger(row.start_line) && row.start_line > 0);
    assert.ok(Number.isSafeInteger(row.end_line) && row.end_line >= row.start_line);
    assert.ok(Number.isSafeInteger(row.start_byte) && row.start_byte >= 0);
    assert.ok(Number.isSafeInteger(row.end_byte) && row.end_byte > row.start_byte);
    const identity = JSON.stringify([row.path, row.entity_id]);
    const range = [row.start_line, row.end_line, row.start_byte, row.end_byte];
    if (entities.has(identity)) assert.deepEqual(entities.get(identity), range);
    else entities.set(identity, range);
  }
}

function itemFor(task, row) {
  const offset = task.source_byte_offsets[row.path] ?? 0;
  return {
    path: row.path, rank: row.rank,
    range: { kind: "text", start_line: row.start_line, end_line: row.end_line },
    source_bytes: { start_byte: row.start_byte + offset, end_byte: row.end_byte + offset },
  };
}

function findFirstRanks(task, rows, items, level) {
  return task[level + "_targets"].map((target) => {
    let best = null;
    for (const row of rows) {
      if (row.path !== target.path) continue;
      if (level === "entity") {
        const match = entityMatch(items[row.rank - 1], [target], task.use_bytes);
        assert.equal(match.possible.length, 0, task.key + ": ambiguous match " + target.id);
        if (!match.hits.length) continue;
      }
      best = row;
      break;
    }
    return { ...target, rank: best?.rank ?? null, document_id: best?.document_id ?? null };
  });
}

function medianFirstRank(questions) {
  // An unreturned first hit is later than any rank in the measured prefix.
  const ranks = questions.map((q) => q.first_rank ?? Infinity).sort((a, b) => a - b);
  const mid = Math.floor(ranks.length / 2);
  const value = (ranks[mid] + ranks[Math.floor((ranks.length - 1) / 2)]) / 2;
  return Number.isFinite(value) ? value : null;
}

const queries = [];
const targets = [];
const depths = [];
const inputDigests = {};
let checkedWithUpstream = 0;
for (const task of tasks) {
  const rawBytes = await readFile(join(input, task.key, "raw.json"));
  inputDigests[task.key] = hash(rawBytes);
  const raw = JSON.parse(rawBytes);
  for (const field of ["key", "suite", "group", "query", "revision"]) assert.equal(raw[field], task[field], field);
  assert.equal(raw.ranking_unit, "fragment");
  assert.equal(raw.limit, Math.max(...cutoffs));
  validateRows(raw.rows, task, raw.limit, raw.exhausted);
  const items = raw.rows.map((r) => itemFor(task, r));
  const smaller = cutoffs.filter((k) => k < raw.limit).map((k) => {
    const rows = raw.direct_k_rows[k];
    validateRows(rows, task, k, raw.exhausted);
    const prefix = raw.rows.slice(0, k);
    const ids = new Set(prefix.map((r) => r.document_id));
    const common = rows.filter((r) => ids.has(r.document_id)).length;
    const orderDiffers = prefix.length !== rows.length || rows.some((r, i) => r.document_id !== prefix[i]?.document_id);
    const audit = raw.audit.direct_k_vs_200_prefix[k];
    assert.equal(audit.id_overlap, common);
    assert.equal(audit.same_order, !orderDiffers);
    return {
      k, rows, items: rows.map((r) => itemFor(task, r)),
      prefix_only_fragments: prefix.length - common, direct_only_fragments: rows.length - common,
      order_differs: orderDiffers,
    };
  });
  const upstream = task.eligibility === "disputed" ? null : scoreQaRetrieval(items, {
    ...task, diagnostic_eligible: true, review: { correctness: "reviewed" },
  }, { entityByteRanges: task.use_bytes });
  if (upstream) checkedWithUpstream++;
  for (const level of ["entity", "file"]) {
    const cohort = level === "file" ? task.file_eligibility : task.eligibility;
    const common = { suite: task.suite, key: task.key, task_id: task.task_id, level, cohort };
    const ranked = findFirstRanks(task, raw.rows, items, level);
    const first = Math.min(...ranked.map((t) => t.rank ?? Infinity));
    const query = {
      ...common, query: task.query, repository: task.repository, revision: task.revision,
      results: raw.rows.length, gold: ranked.length, first_rank: Number.isFinite(first) ? first : null,
    };
    assert.ok(query.gold > 0);
    for (const k of cutoffs) {
      query["found_at_" + k] = ranked.filter((t) => t.rank !== null && t.rank <= k).length;
      query["recall_at_" + k] = query["found_at_" + k] / query.gold;
    }
    if (upstream) {
      assert.deepEqual(upstream[level].target_ranks, ranked.map((t) => (t.rank ?? Infinity) <= 10 ? t.rank : null));
      assert.equal(upstream[level].recall_at_10, query.recall_at_10);
    }
    queries.push(query);
    targets.push(...ranked.map((t) => ({ ...common, ...t })));
    for (const {k, rows, items, prefix_only_fragments, direct_only_fragments, order_differs} of smaller) {
      const direct = findFirstRanks(task, rows, items, level);
      const prefixHits = new Set(ranked.filter((t) => (t.rank ?? Infinity) <= k).map((t) => t.id));
      const directHits = new Set(direct.filter((t) => t.rank !== null).map((t) => t.id));
      depths.push({
        ...common, k, gold: query.gold, prefix_hits: prefixHits.size, direct_hits: directHits.size,
        prefix_only_gold: [...prefixHits].filter((id) => !directHits.has(id)),
        direct_only_gold: [...directHits].filter((id) => !prefixHits.has(id)),
        prefix_only_fragments, direct_only_fragments, order_differs,
      });
    }
  }
}

const blocks = [];
for (const [suite, level, cohort, questionCount, gold] of [
  ["sweqa", "entity", "diagnostic", 17, 88],
  ["quarry", "entity", "diagnostic", 20, 107],
  ["sweqa", "file", "formal", 20, 39],
  ["quarry", "file", "diagnostic", 20, 30],
  ["sweqa", "entity", "disputed", 3, 26],
]) {
  const members = queries.filter((q) => q.suite === suite && q.level === level && q.cohort === cohort);
  assert.equal(members.length, questionCount);
  assert.equal(members.reduce((n, q) => n + q.gold, 0), gold);
  const at = {};
  const direct_query_check = {};
  for (const k of cutoffs) {
    const hits = members.reduce((n, q) => n + q["found_at_" + k], 0);
    const hitQuestions = members.filter((q) => q["found_at_" + k] > 0).length;
    at[k] = {
      macro_recall: members.reduce((n, q) => n + q["recall_at_" + k], 0) / members.length,
      micro_recall: hits / gold, found_targets: hits, hit_questions: hitQuestions, hit_rate: hitQuestions / members.length,
    };
    if (k === Math.max(...cutoffs)) continue;
    const byDepth = depths.filter((d) => d.suite === suite && d.level === level && d.cohort === cohort && d.k === k);
    assert.equal(byDepth.length, members.length);
    const directMacro = byDepth.reduce((n, d) => n + d.direct_hits / d.gold, 0) / byDepth.length;
    direct_query_check[k] = {
      direct_macro_recall: directMacro, macro_difference: directMacro - at[k].macro_recall,
      direct_hits: byDepth.reduce((n, d) => n + d.direct_hits, 0),
      gold_set_differs_questions: byDepth.filter((d) => d.prefix_only_gold.length || d.direct_only_gold.length).length,
      prefix_only_gold: byDepth.reduce((n, d) => n + d.prefix_only_gold.length, 0),
      direct_only_gold: byDepth.reduce((n, d) => n + d.direct_only_gold.length, 0),
      fragment_set_differs_questions: byDepth.filter((d) => d.prefix_only_fragments || d.direct_only_fragments).length,
      fragment_order_differs_questions: byDepth.filter((d) => d.order_differs).length,
    };
  }
  blocks.push({ suite, level, cohort, questions: members.length, gold, median_first_rank: medianFirstRank(members), at, direct_query_check });
}
assert.equal(queries.length, 80);
assert.equal(targets.length, 290);
assert.equal(depths.length, 240);
assert.equal(checkedWithUpstream, 37);
function csv(keys, rows) {
  const field = (v) => '"' + String(v ?? "").replaceAll('"', '""') + '"';
  return [keys, ...rows.map((r) => keys.map((k) => r[k]))].map((r) => r.map(field).join(",")).join("\n") + "\n";
}
const summary = {
  method: "fts", ranking_unit: "raw fragment", limit: Math.max(...cutoffs),
  tasks: tasks.length, groups: 31,
  completeness: { manifest_sha256: hash(manifestBytes), raw_sha256: inputDigests,
    upstream_top10_checked_tasks: checkedWithUpstream, query_level_rows: queries.length, target_rows: targets.length },
  blocks,
};
await mkdir(output, { recursive: true });
await writeFile(join(output, "fts-targets.csv"), csv([
  "suite", "key", "task_id", "level", "cohort", "id", "path", "symbol", "start_line", "end_line",
  "start_byte", "end_byte", "rank", "document_id",
], targets));
await writeFile(join(output, "fts-queries.csv"), csv(Object.keys(queries[0]), queries));
const depthCsv = depths.map((d) => ({
  ...d, prefix_only_gold: JSON.stringify(d.prefix_only_gold), direct_only_gold: JSON.stringify(d.direct_only_gold),
}));
await writeFile(join(output, "fts-depths.csv"), csv(Object.keys(depthCsv[0]), depthCsv));
await writeFile(join(output, "fts-summary.json"), JSON.stringify(summary, null, 2) + "\n");
console.log(JSON.stringify(blocks));
