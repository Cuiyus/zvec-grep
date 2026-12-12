// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { lstat, readFile } from "node:fs/promises";
import { extname, join } from "node:path";
import { run } from "../core/io.mjs";

// Derive a reproducible vocabulary from tracked source alone. Never inspect
// questions, annotations, results, ignored files, symlinks or external corpora.
export async function compoundWords(root, extensions) {
  const counts = new Map();
  const { stdout } = await run("git", ["-C", root, "ls-files", "-z"]);
  for (const name of stdout.split("\0")) {
    if (!extensions.has(extname(name).toLowerCase())) continue;
    const path = join(root, name);
    const stat = await lstat(path);
    if (!stat.isFile() || stat.size > 1_000_000) continue;
    const bytes = await readFile(path);
    if (bytes.includes(0)) continue;
    const terms = bytes.toString("utf8")
      .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
      .replace(/([A-Z])([A-Z][a-z])/g, "$1 $2")
      .toLowerCase()
      .match(/[a-z]+/g);
    for (const word of new Set(terms)) {
      if (word.length >= 3 && word.length <= 16)
        counts.set(word, (counts.get(word) ?? 0) + 1);
    }
  }
  const words = [...counts].filter(([, n]) => n >= 2)
    .sort(([a, x], [b, y]) => y - x || (a < b ? -1 : 1))
    .slice(0, 3000).map(([word]) => word);
  assert.ok(words.length, "No repeated code words in corpus");
  return words.join(" ");
}

export async function lexicalArguments(variant, root, extensions) {
  assert.match(variant, /^(base|A|B|C|AB|AC|BC|ABC)$/);
  // Keep document controls on automatic workspace detection.
  if (!extensions || variant === "base") return [];
  const filters = ["code", "lowercase"];
  const args = [];
  if (variant.includes("C")) {
    const words = await compoundWords(root, new Set(extensions));
    filters.push("code_compound");
    args.push("--fts-extra-params", JSON.stringify({ code_compound_words: words }));
  }
  if (variant.includes("B")) filters.push("code_ngrams");
  if (variant.includes("A")) filters.push("code_stem");
  return ["--fts-filter", filters.join(","), ...args];
}
