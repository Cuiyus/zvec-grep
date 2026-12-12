import assert from "node:assert/strict";
import {
  summarizeDiagnosticRetrieval,
  summarizeQaRetrieval,
  summarizeRepeatedQaRetrieval,
} from "./entities.mjs";

export const READING_BUDGETS = Object.freeze([32 * 1024, 64 * 1024]);
const metric = (bytes) => "entity_recall_at_10_" + bytes / 1024 + "kib";

// Use the parsed headers and source line identities. Only the encoded MCP text
// determines where a budget ends, including diagnostics, metadata and newlines.
function visibleEnds(bytes, items, limit) {
  const head = bytes.subarray(0, limit);
  const prefix =
    bytes.length <= limit ? head : head.subarray(0, head.lastIndexOf(10) + 1);
  const ends = [];
  let item;
  for (const line of prefix.toString().split("\n")) {
    const next = items[item?.rank ?? 0];
    if (line === next?.header) {
      item = next;
      const { range, source_lines: rows } = item;
      // Sparse or unnumbered output cannot prove contiguous source coverage.
      // Retain the rank as unknown rather than compacting later results.
      if (
        range.kind !== "text" ||
        rows[range.end_line - range.start_line]?.line !== range.end_line
      )
        ends.push(null);
      continue;
    }
    if (!item || ends[item.rank - 1] === null) continue;
    const numbered =
      item.matched_by === null
        ? /^ {2}(\d+): /.exec(line)
        : /^(\d+)[:-]?\t/.exec(line);
    // Some versions number a final empty line beyond the stated range.
    if (numbered && Number(numbered[1]) <= item.range.end_line)
      ends[item.rank - 1] = Number(numbered[1]);
  }
  return ends;
}

/** Record only the last readable source line at each native position. */
export function readingCutoffs({ text, items }, locations = items) {
  const bytes = Buffer.from(text, "utf8");
  const result = Object.fromEntries(
    READING_BUDGETS.map((limit) => [limit, visibleEnds(bytes, items, limit)]),
  );
  validateReadingCutoffs(result, locations, bytes.length);
  return result;
}

export function validateReadingCutoffs(cutoffs, items, outputBytes) {
  assert.deepEqual(
    Object.keys(cutoffs),
    READING_BUDGETS.map(String),
    "unexpected reading budgets",
  );
  let previous = [];
  for (const limit of READING_BUDGETS) {
    const ends = cutoffs[limit];
    const complete = outputBytes <= limit;
    assert.ok(
      Array.isArray(ends) &&
        ends.length <= items.length &&
        (!complete || ends.length === items.length) &&
        ends.length >= previous.length,
      "invalid reading prefix length",
    );
    for (const [index, line] of ends.entries()) {
      const { rank, range, source_bytes, source_lines } = items[index];
      assert.equal(rank, index + 1);
      if (
        source_bytes ||
        (range?.kind === "text" &&
          source_lines?.[range.end_line - range.start_line]?.line ===
            range.end_line)
      )
        assert.notEqual(line, null, "missing reading cutoff for verified text");
      if (line !== null) {
        assert.ok(
          range?.kind === "text" &&
            Number.isSafeInteger(line) &&
            line >= range.start_line &&
            line <= range.end_line &&
            ((!complete && index === ends.length - 1) ||
              line === range.end_line),
          "invalid reading cutoff",
        );
      }
      if (index < previous.length)
        assert.ok(
          previous[index] === null
            ? line === null
            : line !== null && previous[index] <= line,
          "reading cutoffs must be nested",
        );
    }
    previous = ends;
  }
}

function clip(call, limit) {
  const items = call.reading_cutoffs[limit].map((line, index) => {
    const item = call.items[index];
    // The final visible line is complete. For pilots the scorer requires both
    // this line bound and containment in the original byte-aligned Entity.
    return {
      ...item,
      range:
        line === null ? { kind: "other" } : { ...item.range, end_line: line },
    };
  });
  return { ...call, items };
}

export function summarizeReadingBudget(
  calls,
  pair,
  { entityByteRanges = false } = {},
) {
  if (
    calls.length !== 5 ||
    calls.some(
      (c) =>
        c.status === "failed" ||
        c.status === "harness_invalid" ||
        (c.execution_status !== undefined &&
          c.execution_status !== "success") ||
        c.reading_cutoffs == null,
    )
  )
    return null;
  for (const call of calls)
    validateReadingCutoffs(
      call.reading_cutoffs,
      call.items,
      call.visible_output_bytes,
    );
  const score = entityByteRanges
    ? summarizeDiagnosticRetrieval
    : summarizeRepeatedQaRetrieval;
  return Object.fromEntries(
    READING_BUDGETS.map((limit) => {
      const result = score(
        calls.map((c) => clip(c, limit)),
        pair,
        { entityByteRanges },
      );
      return [metric(limit), result.entity?.recall_at_10 ?? null];
    }),
  );
}

export function summarizeBudgetRows(rows) {
  const result = { metric_task_counts: {} };
  const ordered = [...rows].sort((a, b) =>
    String(a.task_id).localeCompare(String(b.task_id), "en"),
  );
  for (const limit of READING_BUDGETS) {
    const key = metric(limit);
    const values = ordered
      .map((row) => row.reading_budget?.[key])
      .filter(Number.isFinite);
    result.metric_task_counts[key] = values.length;
    result[key] = values.length
      ? values.reduce((sum, x) => sum + x, 0) / values.length
      : null;
  }
  return result;
}

// Keep older reports byte-for-byte comparable when no prefixes were captured.
export function summarizeQaWithBudgets(rows) {
  const summary = summarizeQaRetrieval(rows);
  if (rows.some((row) => Object.hasOwn(row, "reading_budget"))) {
    const eligible = rows.filter(
      (row) =>
        row.status !== "harness_invalid" &&
        (row.qa_quality_mean ?? row.qa_retrieval)?.status === "diagnostic",
    );
    const { metric_task_counts, ...scores } = summarizeBudgetRows(eligible);
    Object.assign(summary.diagnostic.entity, scores);
    Object.assign(
      summary.diagnostic.entity.metric_task_counts,
      metric_task_counts,
    );
  }
  return summary;
}
