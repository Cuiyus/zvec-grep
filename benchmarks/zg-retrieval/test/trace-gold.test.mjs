import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { loadPilot } from "../expansion/datasets.mjs";
import { pilotQaTargets } from "../expansion/gold.mjs";
import {
  scoreGoldStages,
  summarizeGoldStages,
} from "../metrics/gold-stages.mjs";
import {
  goldStagesMarkdown,
  writeGoldStages,
} from "../reports/gold-stages.mjs";
import { buildTraceData } from "../reports/trace-data.mjs";

const { gold, lock, modes } = await loadPilot("quarry");

function fixture(legacy = false) {
  const qa_gold = legacy ? gold.originalIdentity : gold.identity;
  const rows = [],
    calls = [];
  for (const { id, query } of lock.tasks) {
    const entry = (legacy ? gold.originalTasks : gold.tasks)[id];
    const pair = pilotQaTargets(entry);
    for (const mode of modes) {
      rows.push({ task_id: id, mode, query, dispute: entry.dispute });
      for (let repetition = 1; repetition <= 5; repetition++)
        calls.push(
          scoreGoldStages({
            capture: null,
            items: [],
            taskId: id,
            pair,
            mode,
            repetition,
            qualification: entry.dispute ? "unavailable" : "diagnostic",
          }),
        );
    }
  }
  const summary = summarizeGoldStages(calls);
  if (!legacy) summary.qa_gold = qa_gold;
  return {
    reports: {
      quarry: {
        schema_version: legacy ? 3 : 4,
        qa_gold,
        rows,
        gold_stages: summary,
      },
    },
    traces: { quarry: { summary, calls } },
  };
}

async function build(candidate, baseline) {
  const { suites } = await buildTraceData({ candidate, baseline });
  return suites.find(({ id }) => id === "quarry");
}

function unavailable(side) {
  assert.match(side.error, /Stage evidence unavailable/);
  assert.equal(side.summary, null);
  for (const task of side.tasks) {
    assert.deepEqual(task.groups, {});
    assert.deepEqual(task.variants, {});
  }
  assert.deepEqual(
    side.tasks
      .filter((t) => t.qualification === "unavailable")
      .map((t) => t.id),
    [lock.tasks[4].id, lock.tasks[18].id],
  );
}

test("stage evidence is bound to the Gold used for scoring each side", async (t) => {
  const directory = await mkdtemp(join(tmpdir(), "zg-trace-gold-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const current = fixture();
  const report = current.reports.quarry;
  report.gold_stages = await writeGoldStages(
    directory,
    current.traces.quarry.calls,
    report.qa_gold,
  );
  current.traces.quarry = JSON.parse(
    await readFile(join(directory, "gold-stages.json")),
  );
  assert.deepEqual(current.traces.quarry.summary.qa_gold, report.qa_gold);
  const older = fixture(true);
  const { baseline, candidate } = await build(current, older);
  for (const [side, calls, count] of [
    [baseline, 100, 107],
    [candidate, 90, 102],
  ]) {
    assert.equal(side.error, undefined);
    const groups = side.summary.groups.filter(
      ({ level }) => level === "entity",
    );
    assert.equal(groups.length, 3);
    for (const group of groups) {
      assert.equal(group.calls, calls);
      assert.equal(group.targets, count);
    }
    assert.equal(side.tasks[4].variants.hybrid.length, 5);
  }
  // A re-score can leave the original run's sidecar on disk.
  current.traces = older.traces;
  delete report.gold_stages;
  unavailable((await build(current)).candidate);
  assert.equal(report.rows.filter((row) => row.dispute).length, 6);
});

test("trace rejects changes to eligibility, targets, repetitions or Gold hash even with a consistent summary", async () => {
  for (const mutate of [
    (calls) => {
      for (const c of calls) c.qualification = "diagnostic";
    },
    (calls) => {
      for (const c of calls) c.targets[0].id = "changed";
    },
    (calls) => {
      calls[0].targets[0].path = "wrong.go";
    },
    (calls) => {
      calls[0].repetition = 6;
    },
    (calls) => {
      calls.splice(0, 5);
    },
    (_, identity) => {
      identity.sha256 = "0".repeat(64);
    },
  ]) {
    const side = fixture();
    const trace = side.traces.quarry;
    const identity = { ...gold.identity };
    mutate(trace.calls, identity);
    trace.summary = { ...summarizeGoldStages(trace.calls), qa_gold: identity };
    delete side.reports.quarry.gold_stages;
    unavailable((await build(side)).candidate);
  }
});

test("cached pilot stage summaries require matching Gold without a sidecar", async () => {
  const side = fixture();
  const report = side.reports.quarry;
  delete side.traces;
  assert.deepEqual((await build(side)).candidate.summary, report.gold_stages);
  assert.match(goldStagesMarkdown(report).join("\n"), /Gold covered by index/);
  report.gold_stages = fixture(true).reports.quarry.gold_stages;
  unavailable((await build(side)).candidate);
  const markdown = goldStagesMarkdown(report).join("\n");
  assert.match(markdown, /N\/A/);
  assert.doesNotMatch(markdown, /Gold covered by index/);
});
