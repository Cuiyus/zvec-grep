import assert from "node:assert/strict";
import { stripVTControlCharacters } from "node:util";
import { posix, win32 } from "node:path";
import { parseBoxes } from "./box.mjs";

function parsePages(value, count, matched) {
  assert.match(
    value,
    /^\d+(?:\s*,\s*\d+)*$/,
    matched ? "invalid matched page metadata" : "invalid PDF pages",
  );
  const pages = value.split(",").map(Number);
  assert.equal(
    new Set(pages).size,
    pages.length,
    matched ? "duplicate matched page reference" : "duplicate pages",
  );
  assert.ok(
    pages.every((p) => Number.isSafeInteger(p) && p >= 1 && p <= count),
    matched ? "matched page out of file bounds" : "page out of file bounds",
  );
  return pages;
}

/** Parse only public CLI detail metadata; never interpret Source text as fields. */
export function parseDetail(
  stdout,
  { root, documents, limit = 10, platform = process.platform },
) {
  const paths = platform === "win32" ? win32 : posix;
  const text = stripVTControlCharacters(stdout).replaceAll("\r\n", "\n");
  const docMap = new Map(documents.map((d) => [d.path, d]));
  const items = [];
  let path, item, files, boxLines;
  let empty = false;
  for (const raw of text.split("\n")) {
    // Source and box bodies are nested below the result fields. A printed
    // snippet must never introduce its own hit, page, or empty reason.
    if (raw.startsWith("    ")) {
      if (boxLines && raw.trim()) boxLines.push(raw);
      continue;
    }
    const line = raw.trim();
    if (!line) continue;
    boxLines = undefined;
    let m;
    if ((m = /^File\s*: ?(.*)$/i.exec(line))) {
      assert.ok(!path || item, "file without results");
      // The CLI prints one separator space. Further spaces may belong to the file.
      path = m[1].replaceAll("\\", "/");
      if (!docMap.has(path)) path = path.trimStart();
      assert.ok(path, "missing result file");
      if (paths.isAbsolute(path))
        path = paths.relative(root, paths.resolve(path)).replaceAll("\\", "/");
      assert.ok(docMap.has(path), `unrecognized result file: ${path}`);
      item = undefined;
    } else if (/^#\s*\d/.test(line)) {
      assert.ok(path, "result without file");
      // Preserve the exact summary for replay of earlier metadata hashes.
      m = /^#\s*(\d+)(?:\s(.*))?$/.exec(raw.trimStart());
      assert.ok(m, "invalid native rank");
      item = {
        rank: Number(m[1]),
        path,
        summary: m[2] ?? "",
        pages: [],
        boxes: [],
      };
      items.push(item);
    } else if (/^Pages\b/i.test(line)) {
      assert.ok(item && item.pages.length === 0, "ambiguous pages");
      item.pages = parsePages(
        line.replace(/^Pages\s*:\s*/i, ""),
        docMap.get(path).pages,
        false,
      );
    } else if (/^Matched\b/i.test(line)) {
      assert.ok(item, "matched pages without result");
      assert.ok(!item.matched_pages, "duplicate matched pages metadata");
      item.matched_pages = parsePages(
        line.replace(/^Matched\s*:\s*pages\s*:\s*/i, ""),
        docMap.get(path).pages,
        true,
      );
    } else if (item && line.startsWith("Boxes:")) {
      boxLines = [line];
      item.boxLines = boxLines;
    } else if ((m = /^Files:\s*(\d+)$/.exec(line))) {
      files = Number(m[1]);
    } else if (/^(?:Reason:\s*)?No matches\.?$/.test(line)) {
      empty = true;
    } else if (/^Coverage:\s*rg_(?:exhaustive|truncated)\b/.test(line)) {
      assert.fail("unexpected search coverage");
    } else if (/^Status:\s*(?:possibly_stale|stale)\b/.test(line)) {
      assert.fail("stale PDF status");
    }
  }
  assert.ok(!path || item, "file without results");
  assert.ok(items.length <= limit, "too many results");
  if (files !== undefined)
    assert.equal(
      new Set(items.map((i) => i.path)).size,
      files,
      "file count mismatch",
    );
  if (!items.length) assert.ok(empty, "unexplained empty results");
  else assert.ok(!empty, "conflicting empty result and native ranks");
  items.sort((a, b) => a.rank - b.rank);
  for (const [index, hit] of items.entries()) {
    assert.equal(hit.rank, index + 1, "missing or duplicate native ranks");
    assert.ok(hit.pages.length, "missing PDF pages");
    assert.ok(
      (hit.matched_pages ?? []).every((page) => hit.pages.includes(page)),
      "matched page outside entity range",
    );
    if (hit.boxLines) {
      Object.assign(hit, parseBoxes(hit.boxLines, hit.pages));
      delete hit.boxLines;
    }
  }
  return items;
}
