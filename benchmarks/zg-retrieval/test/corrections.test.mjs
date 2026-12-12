import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { sha256 } from "../core/io.mjs";
import { applyCorrections } from "../expansion/corrections.mjs";
import {
  loadPilot,
  originalTargetsForTask,
  targetsForTask,
} from "../expansion/datasets.mjs";
import {
  summarizePilotEntity,
  verifyPilotGoldSources,
} from "../expansion/gold.mjs";

const source = (path) =>
  readFile(new URL(`../expansion/${path}.json`, import.meta.url));
const quarry = await loadPilot("quarry", { embedding: "local" });
const du = await loadPilot("duretrieval", { embedding: "local" });

function score(entry, target, end_byte = target.end_byte) {
  const { path, start_line, end_line, start_byte } = target;
  const item = {
    rank: 1,
    path,
    range: { kind: "text", start_line, end_line },
    source_bytes: { start_byte, end_byte },
  };
  const calls = [1, 2, 3, 4, 5].map((repetition) => ({
    repetition,
    status: "success",
    items: [item],
  }));
  return summarizePilotEntity(calls, entry);
}

test("v2 corrections bind the original Gold and preserve upstream labels", async () => {
  for (const { name, lock, gold } of [quarry, du]) {
    const original = await source(`gold/${name}`);
    const patch = await source(`gold/corrections-${name}-v2`);
    assert.deepEqual(lock, JSON.parse(await source(`data/${lock.suite}`)));
    assert.deepEqual(gold.originalTasks, JSON.parse(original).tasks);
    assert.equal(gold.originalIdentity.sha256, sha256(original));
    assert.equal(gold.identity.id, `${lock.suite}-entity-v2`);
    assert.equal(gold.identity.sha256, sha256(patch));
    const base = { identity: gold.originalIdentity, tasks: gold.originalTasks };
    const changed = JSON.parse(patch);
    changed.base_gold_sha256 = "f".repeat(64);
    assert.throws(() => applyCorrections(base, lock, changed, 2), /pinned/);
    const invalid = JSON.parse(patch);
    const addition = Object.values(invalid.tasks).find((t) => t.add_targets);
    addition.add_targets[0].path = "other";
    assert.throws(() => applyCorrections(base, lock, invalid, 2), /Wrong/);
  }
});

test("Quarry adds missing declarations and scores the requested error class", () => {
  const { lock, gold } = quarry;
  const revised = lock.tasks.map((task) => gold.tasks[task.id]);
  const lines = ({ start_line, end_line }) => [start_line, end_line];
  assert.deepEqual(lines(revised[1].targets.at(-1)), [44, 47]);
  assert.deepEqual(revised[2].targets.slice(-2).map(lines), [
    [22, 23],
    [49, 52],
  ]);
  const error = lock.tasks[14];
  const old = gold.originalTasks[error.id];
  assert.deepEqual(originalTargetsForTask(quarry, error), [
    { path: "lib/EntryModuleNotFoundError.js" },
  ]);
  assert.deepEqual(targetsForTask(quarry, error), [
    { path: "lib/ModuleNotFoundError.js" },
    { path: "lib/Compilation.js" },
  ]);
  const [ctor] = revised[14].targets;
  assert.equal(score(old, ctor).entity.hit_at_1, 0);
  assert.equal(score(revised[14], ctor).entity.hit_at_1, 1);
  assert.equal(score(revised[14], ctor).entity.recall_at_10, 0.5);
  assert.equal(score(revised[14], old.targets[0]).file.hit_at_1, 0);
  for (const [i, { dispute, ...entry }] of revised.entries()) {
    assert.equal(Boolean(dispute), [4, 18].includes(i));
    if (dispute) assert.deepEqual(entry, gold.originalTasks[lock.tasks[i].id]);
  }
});

test("DuRetrieval preserves school File relevance and adds exact damage evidence", () => {
  const { gold, lock } = du;
  const school = gold.tasks[lock.tasks[0].id];
  assert.deepEqual(school.files, gold.originalTasks[lock.tasks[0].id].files);
  assert.equal(school.targets.length, 1);
  assert.equal(
    school.unresolved.at(-1).source_id,
    "a2635150b429b5f2e7f6a19161e5cd48",
  );
  const task = lock.tasks[9];
  const damage = gold.tasks[task.id];
  const answer = damage.targets.at(-1);
  assert.equal(originalTargetsForTask(du, task).length, 6);
  assert.equal(targetsForTask(du, task).length, 7);
  assert.equal(
    answer.sha256,
    sha256("黄字伤害是指伤害增加数值,而白字是指伤害附加数值"),
  );
  assert.equal(score(damage, answer).entity.hit_at_1, 1);
  const partial = score(damage, answer, answer.end_byte - 1);
  assert.equal(partial.file.hit_at_1, 1);
  assert.equal(partial.entity.hit_at_1, 0);
});

test("source checks cover both removed and added files and spans", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "zg-correction-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const group = { root, tasks: [{ id: "id" }] };
  async function entry(path) {
    const text = "foo\nbar";
    await writeFile(join(root, path), text);
    const target = {
      path,
      start_line: 1,
      end_line: 1,
      start_byte: 0,
      end_byte: 3,
      sha256: sha256("foo"),
    };
    return {
      files: [{ path, sha256: sha256(text), bytes: text.length }],
      targets: [target],
    };
  }
  const old = await entry("old");
  const current = await entry("new");
  const verify = () =>
    verifyPilotGoldSources(
      { tasks: { id: current }, originalTasks: { id: old } },
      group,
    );
  assert.deepEqual([...(await verify()).keys()].sort(), ["new", "old"]);
  current.targets[0].end_line = 2;
  await assert.rejects(verify, /positions disagree/);
  current.targets[0].end_line = 1;
  current.targets[0].end_byte = 2;
  await assert.rejects(verify, /Changed Gold span/);
  current.targets[0].end_byte = 3;
  await writeFile(join(root, "old"), "baz\nbar");
  await assert.rejects(verify, /Changed Gold file/);
});
