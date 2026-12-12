import assert from "node:assert/strict";
import test from "node:test";
import { buildCombined } from "../expansion/combined.mjs";
import { loadPilot, targetsForTask } from "../expansion/datasets.mjs";
import { PILOT_PROTOCOL, PILOT_QA_SCORING } from "../expansion/config.mjs";
import { summarizePilotEntity } from "../expansion/gold.mjs";
import {
  additionalPilotScores,
  markdownPilotReport,
  summarizePilotBreakdown,
  summarizePilotRows,
} from "../expansion/run.mjs";
import { scoreFileRetrieval } from "../metrics/files.mjs";
import { scoreNdcg } from "../metrics/ndcg.mjs";
import { summarizeRepeatedQuality } from "../metrics/repetitions.mjs";
import { buildTraceData } from "../reports/trace-data.mjs";

const candidateCommit = "a".repeat(40);

async function fixture(name) {
  const pilot = await loadPilot(name);
  const { lock, gold, modes } = pilot;
  const rows = lock.tasks.flatMap((task) =>
    modes.map((mode) => {
      const targets = targetsForTask(pilot, task);
      const entry = gold.tasks[task.id];
      // Hit only the disputed questions. The primary mean must still be zero.
      const items = entry.dispute
        ? [
            {
              rank: 1,
              path: targets[0].path,
              range: { kind: "text", start_line: 1, end_line: 2 },
              matched_by: null,
            },
          ]
        : [];
      const ends = items.map(() => 2);
      const calls = [1, 2, 3, 4, 5].map((repetition) => ({
        repetition,
        status: "success",
        latency_ms: 1,
        items,
        reading_cutoffs: { 32768: ends, 65536: ends },
        visible_output_bytes: 100,
      }));
      return {
        task_id: task.id,
        query: task.query,
        mode,
        targets,
        calls,
        items,
        status: "success",
        ...(entry.dispute ? { dispute: entry.dispute } : {}),
        output_bytes: 100,
        group_integrity: "verified",
        file: scoreFileRetrieval(items, targets, { exactPaths: true }),
        ndcg: scoreNdcg(items, targets, { exactPaths: true }),
        quality_mean: summarizeRepeatedQuality(calls, targets, {
          includeFileRecall: true,
          exactPaths: true,
        }),
        qa_quality_mean: summarizePilotEntity(calls, entry),
        ...additionalPilotScores(pilot, task, calls),
      };
    }),
  );
  return {
    schema_version: 4,
    reading_budget_version: 1,
    quality_aggregation: "mean_of_five",
    protocol: PILOT_PROTOCOL,
    preview: "full",
    qa_gold: gold.identity,
    original_qa_gold: gold.originalIdentity,
    qa_scoring: PILOT_QA_SCORING,
    suite: lock.suite,
    model: pilot.model,
    candidate_commit: candidateCommit,
    status: "success",
    failures: [],
    rows,
    summary: summarizePilotRows(rows, modes, lock.tasks.length),
    breakdown: summarizePilotBreakdown(pilot, rows),
  };
}

test("Quarry runs all 20 questions and excludes disputes only in reviewed means", async () => {
  const report = await fixture("quarry");
  const check = async () =>
    (await buildCombined({ quarry: report, candidateCommit })).pilots.quarry;
  const result = await check();
  assert.equal(result.status, "success", result.error);
  for (const row of report.summary) {
    assert.equal(row.completed, 20);
    assert.equal(row.qa_retrieval.planned_tasks, 18);
    assert.equal(
      row.qa_retrieval.diagnostic.entity.metric_task_counts
        .entity_recall_at_10_32kib,
      18,
    );
    assert.equal(row.metrics.file_hit_at_1, 0);
    assert.equal(row.original.metrics.file_hit_at_1, 0.1);
    assert.equal(row.original.qa_retrieval.planned_tasks, 20);
  }
  const markdown = markdownPilotReport(report);
  assert.match(markdown, /Disputed \(excluded\)/);
  assert.match(markdown, /Reviewed \| 18\/20/);
  const row = report.rows.find((row) => row.dispute);
  const { suites } = await buildTraceData({
    candidate: { reports: { quarry: report } },
  });
  const tasks = suites.find((suite) => suite.id === "quarry").candidate.tasks;
  assert.equal(
    tasks.filter((t) => t.qualification === "diagnostic").length,
    18,
  );
  assert.equal(
    tasks.find((t) => t.id === row.task_id).excludedReason,
    row.dispute,
  );
  row.calls[0].reading_cutoffs[32768] = [];
  assert.match((await check()).error, /reading prefix/);
  row.calls[0].reading_cutoffs[32768] = [2];
  delete row.dispute;
  assert.match((await check()).error, /Changed dispute/);
});

test("combined report rechecks corrected, historical, budget and support scores", async () => {
  const report = await fixture("duretrieval");
  const check = async () =>
    (await buildCombined({ duretrieval: report, candidateCommit })).pilots
      .duretrieval;
  const result = await check();
  assert.equal(result.status, "success", result.error);
  const row = report.rows.find((row) => row.evidence_roles);
  for (const key of ["original", "reading_budget", "evidence_roles"]) {
    const saved = row[key];
    delete row[key];
    assert.match((await check()).error, new RegExp("Changed " + key));
    row[key] = saved;
  }
  delete report.original_qa_gold;
  assert.match((await check()).error, /Original pilot Gold changed/);
});
