import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const mean = (values) =>
  values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;

// The stage scorer has already applied the suite's verified file, range and
// evidence-set matching rules. A miss is a known result, an unknown is not.
function metrics(targets, rankField) {
  const ranks = targets.map((target) => target.ranks[rankField]);
  if (
    !ranks.length ||
    ranks.some(
      (r) => r !== "miss" && !(Number.isInteger(r) && r >= 1 && r <= 10),
    )
  )
    return null;
  const found = ranks.filter(Number.isInteger);
  return {
    hit_at_1: Number(found.includes(1)),
    recall_at_10: found.length / ranks.length,
    mrr_at_10: found.length ? 1 / Math.min(...found) : 0,
  };
}

function pairedMetrics(calls, level) {
  if (calls.length !== 5) return null;
  const paired = calls.map((call) => {
    const targets = call.targets.filter((t) => t.level === level);
    return [metrics(targets, "rules"), metrics(targets, "selected")];
  });
  if (paired.some(([rules, candidate]) => !rules || !candidate)) return null;
  return Object.fromEntries(
    Object.keys(paired[0][0]).map((metric) => [
      metric,
      [0, 1].map((arm) => mean(paired.map((p) => p[arm][metric]))),
    ]),
  );
}

export function compareRanks(calls) {
  assert.ok(calls.length, "empty rank comparison");
  const groups = new Map();
  for (const call of calls) {
    const id = JSON.stringify([call.task_id, call.mode]);
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(call);
  }
  const rows = [],
    failures = [];
  const modelTimings = [],
    ruleTimings = [];
  let pairedCalls = 0;
  for (const group of groups.values()) {
    const { task_id, mode, qualification } = group[0];
    assert.deepEqual(group.map((c) => c.repetition).sort(), [1, 2, 3, 4, 5]);
    const usable = group.filter(
      (c) => c.state === "observed" && c.rank_comparison,
    );
    for (const call of group) {
      if (!usable.includes(call)) {
        failures.push({
          task_id,
          mode,
          repetition: call.repetition,
          state: call.state,
          error: call.error ?? "missing paired ranking evidence",
          ...(call.model_call_failure
            ? { model_call_failure: call.model_call_failure }
            : {}),
        });
        continue;
      }
      const { visible_code_slots, code_candidates, rules_ms, candidate_ms } =
        call.rank_comparison;
      assert.ok(
        Number.isInteger(visible_code_slots) &&
          visible_code_slots >= 0 &&
          visible_code_slots <= code_candidates,
      );
      for (const ms of [rules_ms, candidate_ms])
        assert.ok(Number.isFinite(ms) && ms >= 0);
      if (visible_code_slots > 0) {
        modelTimings.push(candidate_ms);
        ruleTimings.push(rules_ms);
      }
    }
    pairedCalls += usable.length;
    const eligible = ["formal", "diagnostic"].includes(qualification);
    rows.push({
      task_id,
      query: usable[0]?.query ?? null,
      mode,
      qualification,
      paired_calls: usable.length,
      file: eligible ? pairedMetrics(usable, "file") : null,
      entity: eligible ? pairedMetrics(usable, "entity") : null,
    });
  }
  const summary = [];
  for (const mode of ["hybrid", "fts", "vector"]) {
    for (const level of ["file", "entity"]) {
      for (const qualification of [
        ...new Set(
          rows.filter((r) => r.mode === mode).map((r) => r.qualification),
        ),
      ]) {
        if (!["formal", "diagnostic"].includes(qualification)) continue;
        const eligible = rows.filter(
          (r) => r.mode === mode && r.qualification === qualification,
        );
        const scored = eligible.filter((r) => r[level]);
        summary.push({
          mode,
          level,
          qualification,
          eligible: eligible.length,
          scored: scored.length,
          ...Object.fromEntries(
            ["hit_at_1", "recall_at_10", "mrr_at_10"].map((m) => [
              m,
              [0, 1].map((arm) => mean(scored.map((r) => r[level][m][arm]))),
            ]),
          ),
        });
      }
    }
  }
  const verifiedFailures = failures.filter(
    (failure) => failure.model_call_failure,
  ).length;
  return {
    calls: calls.length,
    paired_calls: pairedCalls,
    verified_model_call_failures: verifiedFailures,
    other_unpaired_calls: failures.length - verifiedFailures,
    model_calls_succeeded: modelTimings.length,
    bypassed_calls: pairedCalls - modelTimings.length,
    mean_rules_ms_on_model_calls: mean(ruleTimings),
    mean_candidate_ms_on_model_calls: mean(modelTimings),
    summary,
    rows,
    failures,
  };
}

const percent = (n) => (n == null ? "N/A" : (n * 100).toFixed(2));
function markdown(report) {
  const { calls, paired_calls, model_calls_succeeded, bypassed_calls } = report;
  const lines = [
    "# Same-pool rank comparison",
    "",
    `Paired ${paired_calls}/${calls} searches. ${model_calls_succeeded} remote calls succeeded and ${bypassed_calls} searches had no visible code. Verified remote call failures: ${report.verified_model_call_failures}. Other unpaired searches: ${report.other_unpaired_calls}.`,
    "",
    `Mean ranking time on paired searches that called the model (rules → model): ${report.mean_rules_ms_on_model_calls?.toFixed(2) ?? "N/A"} → ${report.mean_candidate_ms_on_model_calls?.toFixed(2) ?? "N/A"} ms.`,
    "",
    "| Mode | Gold | Level | Questions scored / eligible | Hit@1 (%) | Recall@10 (%) | MRR@10 (%) |",
    "| --- | --- | --- | ---: | ---: | ---: | ---: |",
    ...report.summary.map(
      (s) =>
        `| ${s.mode} | ${s.qualification} | ${s.level} | ${s.scored}/${s.eligible} | ${[s.hit_at_1, s.recall_at_10, s.mrr_at_10].map((p) => p.map(percent).join(" → ")).join(" | ")} |`,
    ),
    "",
    "## Largest Entity Recall@10 changes",
    "",
  ];
  const deltas = report.rows
    .filter((r) => r.entity)
    .map((r) => ({
      ...r,
      delta: r.entity.recall_at_10[1] - r.entity.recall_at_10[0],
    }));
  for (const [name, direction] of [
    ["Improved", 1],
    ["Regressed", -1],
  ]) {
    const examples = deltas
      .filter((r) => r.delta * direction > 0)
      .sort((a, b) => (b.delta - a.delta) * direction)
      .slice(0, 3);
    lines.push(
      `### ${name}`,
      "",
      ...(examples.length
        ? examples.map(
            (r) =>
              `- ${r.task_id} (${r.mode}), ${r.entity.recall_at_10.map(percent).join(" → ")}%. ${r.query ?? ""}`,
          )
        : ["No observed cases."]),
      "",
    );
  }
  return lines.join("\n");
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const [, , input, output, check] = process.argv;
  const { calls } = JSON.parse(await readFile(input, "utf8"));
  const report = compareRanks(calls);
  await mkdir(output, { recursive: true });
  await writeFile(
    join(output, "rank-comparison.json"),
    JSON.stringify(report, null, 2) + "\n",
  );
  await writeFile(join(output, "rank-comparison.md"), markdown(report));
  assert.equal(
    report.failures.length,
    0,
    "some calls lack verified paired evidence",
  );
  if (check === "--smoke") {
    assert.equal(report.calls, 15);
    assert.equal(
      report.model_calls_succeeded,
      15,
      "smoke test must exercise the model",
    );
  }
}
