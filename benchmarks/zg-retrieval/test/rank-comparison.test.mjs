import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { scoreGoldStages } from "../metrics/gold-stages.mjs";
import { verifiedRerankFailure } from "../core/gold-stage-capture.mjs";
import { compareRanks } from "../rank-comparison.mjs";

const target = (level, rules, selected) => ({
  level,
  ranks: { rules, selected },
});

function calls(taskId, entities) {
  return Array.from({ length: 5 }, (_, index) => ({
    task_id: taskId,
    query: `Question for ${taskId}?`,
    mode: "hybrid",
    repetition: index + 1,
    qualification: "diagnostic",
    state: "observed",
    targets: [target("file", 1, 1), ...entities(index)],
    rank_comparison: {
      visible_code_slots: 10,
      code_candidates: 53,
      rules_ms: 2,
      candidate_ms: 8,
    },
  }));
}

test("each query averages five paired repetitions and has one vote", async (t) => {
  const rules = [1, 2, "miss", "miss", 1];
  const selected = [1, "miss", 2, 2, 1];
  const observed = [
    ...calls("gain", (i) => [target("entity", rules[i], selected[i])]),
    ...calls("loss", () => [
      target("entity", 1, "miss"),
      target("entity", 2, "miss"),
    ]),
  ];
  const report = compareRanks(observed);
  const gain = report.rows.find((row) => row.task_id === "gain").entity;
  assert.deepEqual(gain.hit_at_1, [0.4, 0.4]);
  assert.deepEqual(gain.recall_at_10, [0.6, 0.8]);
  assert.deepEqual(gain.mrr_at_10, [0.5, 0.6]);
  const summary = report.summary.find((row) => row.level === "entity");
  assert.equal(summary.scored, 2);
  assert.deepEqual(summary.recall_at_10, [0.8, 0.4]);
  assert.equal(report.model_calls_succeeded, 10);
  assert.equal(report.mean_rules_ms_on_model_calls, 2);
  assert.equal(report.mean_candidate_ms_on_model_calls, 8);

  const directory = await mkdtemp(join(tmpdir(), "zg-rank-comparison-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const input = join(directory, "stages.json");
  await writeFile(input, JSON.stringify({ calls: observed }));
  const cli = fileURLToPath(new URL("../rank-comparison.mjs", import.meta.url));
  execFileSync(process.execPath, [cli, input, directory]);
  const markdown = await readFile(
    join(directory, "rank-comparison.md"),
    "utf8",
  );
  assert.match(markdown, /### Improved\s+- gain \(hybrid\).*Question for gain/);
  assert.match(
    markdown,
    /### Regressed\s+- loss \(hybrid\).*Question for loss/,
  );
});

test("one unknown rank on either side removes both scores for that level", () => {
  const report = compareRanks([
    ...calls("unknown-rule", (i) => [
      target("entity", i === 4 ? "unobserved" : 1, 1),
    ]),
    ...calls("missing-candidate", (i) => [
      target("entity", 1, i === 0 ? undefined : 1),
    ]),
    ...calls("known-miss", () => [target("entity", "miss", "miss")]),
  ]);
  assert.equal(report.rows[0].entity, null);
  assert.equal(report.rows[1].entity, null);
  assert.deepEqual(report.rows[2].entity.recall_at_10, [0, 0]);
  const entity = report.summary.find((row) => row.level === "entity");
  assert.equal(entity.eligible, 3);
  assert.equal(entity.scored, 1);
  assert.deepEqual(entity.recall_at_10, [0, 0]);
  const file = report.summary.find((row) => row.level === "file");
  assert.equal(file.scored, 3);
  assert.deepEqual(file.recall_at_10, [1, 1]);
});

test("document-only traces retain file ranks and record zero remote calls", () => {
  const path = "article.md";
  const capture = {
    version: 1,
    limit: 10,
    index_observed: true,
    watched_paths: [path],
    routes: { fts: {} },
    sizes: { merged: 1, fused: 1, loaded: 1, selected: 1 },
    files: {
      [path]: {
        entry: {
          recall: { fts: 1 },
          searchable: true,
          merged: true,
          rrf_rank: 1,
          loaded_rrf_rank: 1,
          rules_rank: 1,
          final_rank: 1,
        },
      },
    },
    rank_comparison: {
      code_candidates: 0,
      visible_code_slots: 0,
      rules_ms: 2,
      candidate_ms: 5,
    },
  };
  const observed = Array.from({ length: 5 }, (_, i) =>
    scoreGoldStages({
      taskId: "text-only",
      mode: "fts",
      repetition: i + 1,
      qualification: "diagnostic",
      pair: {
        query: "Which article?",
        file_targets: [{ id: "doc", path }],
        entity_targets: [],
      },
      items: [{ rank: 1, path }],
      capture,
    }),
  );
  assert.ok(observed.every((call) => call.state === "observed"));
  const report = compareRanks(observed);
  assert.equal(report.paired_calls, 5);
  assert.equal(report.bypassed_calls, 5);
  assert.equal(report.model_calls_succeeded, 0);
  assert.equal(report.mean_rules_ms_on_model_calls, null);
  assert.equal(report.mean_candidate_ms_on_model_calls, null);
  assert.equal(report.rows[0].query, "Which article?");
  assert.deepEqual(report.rows[0].file.recall_at_10, [1, 1]);
  assert.equal(report.rows[0].entity, null);
});

test("unavailable calls are counted and never turn into known misses", () => {
  const observed = calls("incomplete", () => [target("entity", 1, 1)]);
  observed[2] = {
    ...observed[2],
    state: "invalid",
    error: "unavailable trace",
  };
  delete observed[3].rank_comparison;
  const report = compareRanks(observed);
  assert.equal(report.paired_calls, 3);
  assert.equal(report.model_calls_succeeded, 3);
  assert.deepEqual(
    report.failures.map((f) => f.repetition),
    [3, 4],
  );
  assert.equal(report.rows[0].file, null);
  assert.equal(report.rows[0].entity, null);
  for (const row of report.summary) {
    assert.equal(row.scored, 0);
    assert.deepEqual(row.recall_at_10, [null, null]);
  }
});

test("only a confirmed rerank product error counts as a failed model call", () => {
  function productError(firstLine) {
    return {
      isError: true,
      content: [{ type: "text", text: firstLine + "\nretryable: false" }],
    };
  }
  const http = productError(
    "error[ZG.ENGINE.RESOURCE_BUSY]: HTTP rerank request failed: status=429",
  );
  const failure = verifiedRerankFailure(http);
  assert.equal(failure.kind, "http");
  assert.equal(failure.status, 429);
  for (const [message, expected] of [
    ["HTTP rerank transport failed", "transport"],
    ["HTTP rerank request timed out", "timeout"],
    [
      "Invalid Qwen rerank results: expected one finite score per candidate index",
      "invalid_response",
    ],
  ]) {
    assert.equal(
      verifiedRerankFailure(
        productError("error[ZG.ENGINE.INTERNAL]: " + message),
      ).kind,
      expected,
    );
  }
  for (const message of [
    "McpError: Request timed out",
    "error[ZG.ENGINE.INTERNAL]: HTTP embedding request failed: status=500",
    "error[ZG.ENGINE.PERMISSION_DENIED]: Qwen reranking requires a Qwen API key",
    "error[ZG.ENGINE.CANCELLED]: HTTP rerank request was cancelled",
    "error[ZG.ENGINE.INVALID_ARGUMENT]: Qwen reranking accepts at most 500 candidates per query, received 501",
  ])
    assert.equal(verifiedRerankFailure(productError(message)), null);
  assert.equal(verifiedRerankFailure({ ...http, isError: false }), null);

  const observed = calls("failed", () => []);
  const missing = (repetition, modelCallFailure) =>
    scoreGoldStages({
      capture: null,
      pair: { file_targets: [], entity_targets: [] },
      items: [],
      taskId: "failed",
      mode: "hybrid",
      qualification: "diagnostic",
      repetition,
      modelCallFailure,
      unavailableReason: "missing search call",
    });
  observed[1] = missing(2, failure);
  observed[2] = missing(3, null);
  const report = compareRanks(observed);
  assert.equal(report.model_calls_succeeded, 3);
  assert.equal(report.verified_model_call_failures, 1);
  assert.equal(report.other_unpaired_calls, 1);
  assert.deepEqual(report.failures[0].model_call_failure, failure);
  assert.equal(report.failures[1].error, "missing search call");
});

test("stage scoring reads the shadow top ten separately from static and final ranks", () => {
  const entry = {
    searchable: true,
    recall: { fts: 1 },
    merged: true,
    rrf_rank: 1,
    loaded_rrf_rank: 1,
    static_rank: 1,
  };
  const promoted = "promoted.rs";
  const demoted = "demoted.rs";
  const call = scoreGoldStages({
    taskId: "different-cutoffs",
    mode: "fts",
    repetition: 1,
    qualification: "diagnostic",
    capture: {
      version: 1,
      limit: 10,
      index_observed: true,
      watched_paths: [promoted, demoted],
      routes: { fts: {} },
      sizes: { merged: 11, fused: 11, loaded: 11, selected: 10 },
      files: {
        [promoted]: { entry: { ...entry, loaded_rrf_rank: 11, final_rank: 1 } },
        [demoted]: { entry: { ...entry, rules_rank: 1, final_rank: null } },
      },
      rank_comparison: {
        code_candidates: 11,
        visible_code_slots: 10,
        rules_ms: 2,
        candidate_ms: 5,
      },
    },
    pair: {
      query: "Which function?",
      file_targets: [promoted, demoted].map((path) => ({ id: path, path })),
      entity_targets: [],
    },
    items: Array.from({ length: 10 }, (_, i) => ({
      rank: i + 1,
      path: i === 0 ? promoted : `filler-${i}.rs`,
    })),
  });
  assert.equal(call.state, "observed");
  assert.deepEqual(
    call.targets.map(({ ranks }) => [ranks.rules, ranks.selected]),
    [
      ["miss", 1],
      [1, "miss"],
    ],
  );
});
