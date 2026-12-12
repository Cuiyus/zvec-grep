import assert from "node:assert/strict";
import test from "node:test";
import {
  locateFullEntity,
  parseVisibleResponse,
} from "../engines/zg/parse.mjs";
import {
  readingCutoffs,
  summarizeBudgetRows,
  summarizeReadingBudget,
  validateReadingCutoffs,
} from "../metrics/budget.mjs";
import { rankedLocations } from "../metrics/repetitions.mjs";

const path = "code.py";
const pair = (targets) => ({
  diagnostic_eligible: true,
  review: { correctness: "reviewed" },
  file_targets: [{ id: path, path }],
  entity_targets: targets.map((t, i) => ({ id: String(i), path, ...t })),
});
const qa = pair([{ start_line: 1, end_line: 2 }]);
const parse = (text) =>
  parseVisibleResponse({ content: [{ type: "text", text }] });
const record = (parsed, items = rankedLocations(parsed.items)) => ({
  status: "success",
  items,
  reading_cutoffs: readingCutoffs(parsed, items),
});
const calls = (call) =>
  Array.from({ length: 5 }, (_, i) => ({ ...call, repetition: i + 1 }));
const expected = (a, b = a) => ({
  entity_recall_at_10_32kib: a,
  entity_recall_at_10_64kib: b,
});
const fit = (start, end, bytes = 32768) =>
  start + "x".repeat(bytes - Buffer.byteLength(start + end)) + end;
const header = "freshness: fresh\n#1 code.py:1-3\nsymbol: 拼接\n  1: ";

test("budgets include UTF-8 headers and framing and stop before partial lines", () => {
  const first = fit(header, "\n");
  const call = record(parse(first + "  2: 数据\n  3: tail"));
  assert.deepEqual(call.reading_cutoffs, { 32768: [1], 65536: [3] });
  assert.deepEqual(summarizeReadingBudget(calls(call), qa), expected(0, 1));
  assert.equal(call.items[0].range.end_line, 3);
  // Cut through a multibyte character and through the newline after a line.
  for (const text of [
    fit(header, "", 32767) + "数\n",
    fit(header, "") + "\n",
  ]) {
    const p = parse(text + "  2: next\n  3: tail");
    assert.deepEqual(readingCutoffs(p), { 32768: [], 65536: [3] });
  }
  // The final source line is complete at EOF, even without a newline.
  assert.deepEqual(
    readingCutoffs(parse(fit(header, "\n  2: next\n  3: tail"))),
    { 32768: [3], 65536: [3] },
  );
});

test("legacy output retains native ranks, ignores a terminal empty line and keeps uncertain matches unknown", () => {
  const p = parse(
    "freshness: fresh\n#1 matchedBy=fts other:file\nsource:\n\tunmapped\n#2 matchedBy=fts code.py:1-2\nsource:\n1:\tfirst\n2-\tsecond\n3\t",
  );
  const call = record(p);
  assert.deepEqual(call.reading_cutoffs, {
    32768: [null, 2],
    65536: [null, 2],
  });
  assert.deepEqual(summarizeReadingBudget(calls(call), qa), expected(1));
  const sparse = record(parse(header + "first\n  …\n  3: third"));
  assert.deepEqual(summarizeReadingBudget(calls(sparse), qa), expected(null));
});

test("pilot targets require both byte alignment and a fully visible evidence group", () => {
  const start =
    "freshness: fresh\n#1 code.py:1\n  1: 甲\n#2 code.py:1\n  1: 乙\n#3 padding.txt:1\n  1: ";
  const parsed = parse(fit(start, "\n") + "#4 code.py:2\n  2: finish");
  const file = {
    lines: [
      { text: "甲乙丙", offset: 0 },
      { text: "finish", offset: 10 },
    ],
  };
  const items = rankedLocations(parsed.items);
  for (const [i, item] of items.entries()) {
    if (item.path === path)
      item.source_bytes = locateFullEntity(parsed.items[i], file);
  }
  const call = record(parsed, items);
  const first = { start_line: 1, end_line: 1, start_byte: 0, end_byte: 3 };
  const missing = { ...first, start_byte: 6, end_byte: 9 };
  const last = { start_line: 2, end_line: 2, start_byte: 10, end_byte: 16 };
  const group = {
    evidence_sets: [
      { id: "both", spans: [first, last] },
      { id: "other", spans: [missing] },
    ],
  };
  const score = (target) =>
    summarizeReadingBudget(calls(call), pair([target]), {
      entityByteRanges: true,
    });
  assert.deepEqual(score(first), expected(1));
  assert.deepEqual(score(missing), expected(0));
  assert.deepEqual(score(group), expected(0, 1));
  delete items[0].source_bytes;
  assert.deepEqual(score(first), expected(null));
});

test("a pilot Entity crossing the cutoff cannot use later source bytes for credit", () => {
  const text = fit(header, "\n") + "  2: target\n  3: tail";
  const parsed = parse(text);
  const first = parsed.items[0].source_lines[0].text;
  const offset = Buffer.byteLength(first) + 1;
  const items = rankedLocations(parsed.items);
  items[0].source_bytes = { start_byte: 0, end_byte: offset + 11 };
  const gold = pair([
    { start_line: 2, end_line: 2, start_byte: offset, end_byte: offset + 6 },
  ]);
  assert.deepEqual(
    summarizeReadingBudget(calls(record(parsed, items)), gold, {
      entityByteRanges: true,
    }),
    expected(0, 1),
  );
});

test("budget averages require five known calls and weight each scored question once", () => {
  const empty = record(parse("freshness: fresh\nNo matches."));
  const hit = record(parse(header + "one\n  2: two\n  3: three"));
  const mixed = calls(empty);
  mixed[0] = { ...hit, repetition: 1 };
  const mean = summarizeReadingBudget(mixed, qa);
  assert.deepEqual(mean, expected(0.2));
  assert.equal(summarizeReadingBudget(mixed.slice(1), qa), null);
  assert.equal(
    summarizeReadingBudget(calls({ ...hit, status: "failed" }), qa),
    null,
  );
  assert.equal(
    summarizeReadingBudget(
      calls({ ...hit, execution_status: "product_error" }),
      qa,
    ),
    null,
  );
  assert.equal(
    summarizeReadingBudget(calls({ ...hit, reading_cutoffs: undefined }), qa),
    null,
  );
  assert.deepEqual(
    summarizeReadingBudget(mixed, pair([]), { entityByteRanges: true }),
    expected(null),
  );
  assert.deepEqual(
    summarizeReadingBudget(mixed, { ...qa, diagnostic_eligible: false }),
    expected(null),
  );
  assert.deepEqual(
    summarizeBudgetRows([
      { reading_budget: mean },
      { reading_budget: expected(null, 1) },
      { reading_budget: null },
    ]),
    {
      ...expected(0.2, 0.6),
      metric_task_counts: expected(1, 2),
    },
  );
});

test("cutoff validation rejects out-of-range lines, skipped ranks and shrinking budgets", () => {
  const { items } = parse(
    header + "one\n  2: two\n  3: three\n#2 next.py:5\n  5: next",
  );
  for (const [short, long] of [
    [[0], [3]],
    [[4], [4]],
    [
      [1, 5],
      [3, 5],
    ],
    [[3], [2]],
    [[3], []],
    [[null], [3]],
    [
      [3, 5, 6],
      [3, 5, 6],
    ],
  ])
    assert.throws(
      () => validateReadingCutoffs({ 32768: short, 65536: long }, items),
      /reading/,
    );
  assert.throws(() => validateReadingCutoffs({ 32768: [3] }, items), /reading/);
  for (const ends of [[], [3], [null, 5], [3, null]]) {
    assert.throws(
      () => validateReadingCutoffs({ 32768: ends, 65536: ends }, items, 100),
      /reading/,
    );
  }
});
