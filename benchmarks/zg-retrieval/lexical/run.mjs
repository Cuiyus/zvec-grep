// SPDX-License-Identifier: Apache-2.0
// Separate diagnostics. Never add these questions to the frozen CI suites.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { basename, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  loadSuite,
  objectHash,
  prepareCorpus,
  repositorySlug,
  sha256,
} from "../core/lib.mjs";
import { indexSelectionArguments } from "../engines/zg/run.mjs";
import { loadPilot, verifyQuarrySource } from "../expansion/datasets.mjs";
import { validatePilotGold } from "../expansion/gold.mjs";
import { main } from "../expansion/run.mjs";

const input = (path) => readFile(new URL(path, import.meta.url));
// This file freezes both the upstream question identities and extra labels.
const SWE_LOCK_SHA256 =
  "8f78bf8e2bb3427bc1a07ea1d2e0bce55812aff6757484eeefb8e7674f496d5f";

async function prepare(group, output) {
  const root = await prepareCorpus(
    {
      repository: group.id,
      url: `https://github.com/${group.repository}.git`,
      commit: group.sourceCommit,
    },
    join(output, "corpus"),
  );
  return { ...group, root, captureSourceInventory: true };
}

function groupByCheckout(pilot, describe) {
  const groups = new Map();
  for (const task of pilot.lock.tasks) {
    const spec = describe(task);
    const group = groups.get(spec.id) ?? { ...spec, tasks: [] };
    const { tasks, ...checkout } = group;
    assert.deepEqual(checkout, spec, "inconsistent shared checkout");
    tasks.push({
      id: task.id,
      query: task.query,
      targets: pilot.gold.tasks[task.id].files.map(({ path }) => ({ path })),
    });
    groups.set(spec.id, group);
  }
  return { ...pilot, groups: [...groups.values()], prepare };
}

async function quarry() {
  const base = await loadPilot("quarry", { embedding: "local" });
  const lockBytes = await input("quarry/quarry30.json");
  const lock = JSON.parse(lockBytes);
  const mappings = JSON.parse(await input("quarry/corpora.json"));
  const goldBytes = await input("quarry/gold.json");
  const gold = JSON.parse(goldBytes);
  assert.equal(lock.suite, "quarry30");
  for (const key of [
    "model",
    "source_url",
    "source_revision",
    "queries_sha256",
    "gold_preimage_sha256",
  ])
    assert.equal(lock[key], base.lock[key], key);
  validatePilotGold(gold, lock, lockBytes, base.config.goldVersion);
  assert.deepEqual(
    Object.keys(mappings).sort(),
    lock.tasks.map(({ id }) => id).sort(),
  );
  const pilot = {
    ...base,
    name: lock.suite,
    lock,
    config: {
      ...base.config,
      suite: lock.suite,
      taskCount: lock.tasks.length,
      report: {
        title: "Quarry · additional preimage queries",
        note: base.config.report.note,
      },
    },
    gold: {
      identity: {
        id: "quarry30-entity-v1",
        sha256: sha256(goldBytes),
        corpora_sha256: objectHash(mappings),
      },
      tasks: gold.tasks,
    },
    verifySource: verifyQuarrySource,
  };
  return groupByCheckout(pilot, (task) => {
    const { id, extension, repository, revision } = mappings[task.id];
    assert.match(id, /^task-[1-9]\d*$/);
    assert.equal(repository, task.repository);
    assert.equal(revision, task.revision);
    assert.match(revision, /^[a-f0-9]{40}$/);
    assert.ok(
      base.lock.tasks.some((row) => row.repository === repository),
      "unknown repository",
    );
    assert.equal(extension, base.config.fileExtensions[task.language]);
    assert.ok(task.positive_units.length > 0);
    for (const unit of task.positive_units) {
      assert.equal(unit.revision, revision);
      assert.equal(unit.image_stage, "preimage");
      assert.ok(unit.path.endsWith(`.${extension}`));
    }
    assert.ok(
      !base.lock.tasks.some(
        (original) => original.id === task.id || original.query === task.query,
      ),
      "original Quarry question repeated",
    );
    return {
      id,
      repository,
      sourceCommit: revision,
      indexGlob: `*.${extension}`,
    };
  });
}

async function sweqa() {
  const { lock, protocol, qa_scoring } = await loadSuite({
    embedding: "local",
  });
  const bytes = await input("swe/extra.json");
  const extra = JSON.parse(bytes);
  assert.equal(extra.suite, "sweqa-extra30");
  assert.equal(extra.schema_version, 1);
  assert.equal(extra.benchmark, lock.source.benchmark);
  assert.equal(extra.benchmark_revision, lock.source.benchmark_revision);
  const tasks = [];
  const labels = {};
  for (const [id, row] of Object.entries(extra.tasks)) {
    assert.equal(id, row.task_id);
    assert.equal(
      id,
      `${basename(row.source_file, ".jsonl")}:${row.source_index}`,
    );
    assert.equal(row.query_sha256, sha256(row.query));
    const original = lock.tasks.find((q) => q.source_file === row.source_file);
    assert.equal(row.repository, original.repository);
    assert.equal(row.repository_commit, original.repository_commit);
    assert.ok(
      !lock.tasks.some((q) => q.task_id === id || q.query === row.query),
      "original SWE-QA question repeated",
    );
    assert.ok(row.entity_targets.length > 0);
    labels[id] = {
      files: row.file_targets,
      targets: row.entity_targets,
      unresolved: [],
    };
    tasks.push({
      id,
      repository: row.repository,
      revision: row.repository_commit,
      query: row.query,
      positive_units: row.entity_targets.map((target) => ({
        ...target,
        unit_key: target.id,
      })),
    });
  }
  // Verify source files and evidence bytes like the other pilots. Public
  // SWE-QA results still use the original inclusive line containment rule.
  const pilot = {
    name: "sweqa30",
    lock: { tasks, suite: "sweqa30", index_selection: protocol.index_selection },
    config: {
      targetKind: "positive_units",
      indexTimeoutMinutes: 40,
      breakdownBy: "repository",
      report: { title: "SWE-QA · additional questions", note: extra.scope },
    },
    scoring: { ...qa_scoring, range: "source_lines" },
    modes: protocol.modes,
    model: protocol.model,
    gold: {
      identity: { id: extra.suite, sha256: sha256(bytes) },
      tasks: labels,
    },
  };
  validatePilotGold(
    {
      schema_version: 1,
      suite: pilot.lock.suite,
      source_lock_sha256: SWE_LOCK_SHA256,
      tasks: labels,
    },
    pilot.lock,
    bytes,
    1,
  );
  return groupByCheckout(pilot, (task) => ({
    id: repositorySlug(task.repository),
    repository: task.repository,
    sourceCommit: task.revision,
    indexArguments: indexSelectionArguments(protocol),
  }));
}

export async function loadExtension(name) {
  assert.ok(["sweqa30", "quarry30"].includes(name), "unknown extension");
  const pilot = await (name === "sweqa30" ? sweqa() : quarry());
  const tasks = pilot.lock.tasks;
  assert.equal(tasks.length, 30);
  assert.equal(new Set(tasks.map((t) => t.query)).size, tasks.length);
  assert.equal(new Set(tasks.map((t) => t.id)).size, tasks.length);
  return pilot;
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
)
  await main(process.argv.slice(2), loadExtension);
