// SPDX-License-Identifier: Apache-2.0
// Run on the Actions runner before deleting its checkouts and native indexes.
import assert from "node:assert/strict";
import { join, resolve } from "node:path";
import { repositorySlug } from "../core/corpus.mjs";
import { inside, readJson, run, writeJson } from "../core/io.mjs";
import { summarizeQaRetrieval } from "../metrics/entities.mjs";
import { summarizeGoldStages } from "../metrics/gold-stages.mjs";
import { summarizeMeasurements } from "../metrics/measurements.mjs";

const [suite, variant, output, destination] = process.argv.slice(2);
assert.ok(
  destination && variant && output,
  "Usage: node summary.mjs <suite> <variant> <output> <metrics.json>",
);
assert.match(suite, /^(sweqa|quarry|aacr|sweqa30|quarry30|beir|duretrieval)$/);
const report = await readJson(join(output, "report.json"));
const swe = suite === "sweqa";
assert.ok(swe ? report.integrity_passed : report.status === "success");
assert.equal(report.quality_aggregation, "mean_of_five");
const rows = swe ? report.tasks : report.rows;
const key = ({ task_id, mode }) => `${mode}/${task_id}`;
const isControl = (row) => row.evaluation_role === "lookup_control";
const stages = report.gold_stages
  ? Map.groupBy((await readJson(join(output, "gold-stages.json"))).calls, key)
  : null;

function measurements(group) {
  const calls = group.flatMap((row) =>
    row.measurement_observations ??
    row.calls.map((call) => ({ ...call, execution_status: call.status })),
  );
  const stats = summarizeMeasurements(calls);
  assert.equal(stats.latency_sample_count, group.length * 5);
  return {
    latency_sample_count: stats.latency_sample_count,
    latency_median_ms: stats.latency_ms_p50,
    latency_mean_ms: stats.latency_ms_mean,
  };
}

// Use the same target weighting as the Gold stages report. Missing evidence
// makes the corresponding fraction unknown, never a retrieval miss.
function coverage(group) {
  if (!stages) return null;
  const calls = group
    .filter((row) => row.qa_quality_mean?.status === "diagnostic")
    .flatMap((row) => {
      const repeated = stages.get(key(row));
      assert.equal(repeated?.length, 5, key(row));
      return repeated;
    });
  if (!calls.length) return null;
  const { groups } = summarizeGoldStages(calls);
  return Object.fromEntries(
    groups.map(({ level, targets, stages }) => [
      level,
      {
        targets,
        ...Object.fromEntries(
          Object.entries(stages).map(([name, { covered, unknown }]) => [
            name,
            unknown || !targets ? null : covered / targets,
          ]),
        ),
      },
    ]),
  );
}

function score(value) {
  if (!value) return null;
  const { n_relevant, hit_at_10, recall_at_10, rr_at_10 } = value;
  return { n_relevant, hit_at_10, recall_at_10, mrr_at_10: rr_at_10 };
}

function question(row) {
  const { task_id, mode, qa_quality_mean: qa } = row;
  const eligible = qa?.status === "diagnostic";
  return {
    task_id,
    mode,
    lookup_control: isControl(row),
    qualification: qa?.status ?? "unavailable",
    file: eligible ? score(qa.file) : null,
    entity: eligible ? score(qa.entity) : null,
    ...(!swe && { pilot_file: score(row.quality_mean.file) }),
    latency_ms: (row.measurement_observations ?? row.calls).map(
      (call) => call.latency_ms,
    ),
    ...measurements([row]),
    coverage: coverage([row]),
  };
}

function summarize(control) {
  const selected = rows.filter((row) => isControl(row) === control);
  const summary = {};
  for (const [mode, group] of Map.groupBy(selected, (row) => row.mode)) {
    const { diagnostic, unavailable_tasks } = summarizeQaRetrieval(group);
    summary[mode] = {
      planned_tasks: group.length,
      ...diagnostic,
      unavailable_tasks,
      ...measurements(group),
      coverage: coverage(group),
    };
    // Public pilot file metrics also include queries lacking entity labels.
    if (!swe) {
      const pilot = report.summary.find((entry) => entry.mode === mode);
      const { completed, metrics } = control ? pilot.lookup_control : pilot;
      summary[mode].pilot_file = {
        scored_tasks: control ? completed : group.length,
        hit_at_10: metrics.file_hit_at_10,
        recall_at_10: metrics.file_recall_at_10,
        mrr_at_10: metrics.file_mrr_at_10,
      };
    }
  }
  return summary;
}

async function indexMetrics() {
  // Follow the manifest instead of walking consumer, runtime-home or corpus.
  const entries = swe
    ? report.repositories.map((repo) => [repo.repository, repo.index_seconds])
    : Object.entries(report.index_seconds);
  assert.ok(entries.length);
  const corpora = [];
  for (const [id, seconds] of entries) {
    const directory = swe
      ? join(output, repositorySlug(id))
      : join(output, "evidence", id);
    assert.ok(inside(output, directory));
    assert.ok(Number.isFinite(seconds) && seconds >= 0);
    const status = await readJson(
      join(directory, swe ? "stages/before" : "status-before", "status.json"),
    );
    assert.equal(status.index_path, resolve(status.root, ".zvec-grep/index"));
    const { stdout } = await run("du", ["-sb", "--", status.index_path]);
    const bytes = Number(stdout.split("\t")[0]);
    assert.ok(Number.isSafeInteger(bytes) && bytes > 0);
    corpora.push({ id, seconds, bytes });
  }
  return {
    seconds: corpora.reduce((sum, item) => sum + item.seconds, 0),
    bytes: corpora.reduce((sum, item) => sum + item.bytes, 0),
    corpora,
  };
}

const overall = {
  suite,
  variant,
  candidate_commit: report.candidate_commit ?? report.repositories?.[0].candidate_commit,
  qa_gold: report.qa_gold,
  summary: summarize(false),
  lookup_control: summarize(true),
  index: await indexMetrics(),
};
await writeJson(destination, { ...overall, rows: rows.map(question) });
console.log(JSON.stringify(overall));
