"""Run native zg fragment FTS against the same index used for the vector rank export."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from linear_scan import CP, I, N, P, PP, REF, Native, inventory


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp.replace(path)


class FtsNative(Native):
    def __init__(self, path):
        super().__init__(path)
        for name, result, args in [
            ("fts_create", P, []),
            ("fts_destroy", None, [P]),
            ("fts_set_match_string", I, [P, CP]),
            ("fts_get_match_string", CP, [P]),
            ("vector_query_set_fts", I, [P, P]),
        ]:
            function = getattr(self.library, "zvec_" + name)
            function.restype, function.argtypes = result, args
            setattr(self, name, function)

    def search(self, collection, text, k):
        fts, request = self.fts_create(), self.vector_query_create()
        assert fts and request
        try:
            # Fragments::search_fts -> SearchQuery::fts("text", &fts, k).
            match_string = text.replace("\0", " ").encode()
            self.check(self.fts_set_match_string(fts, match_string))
            assert self.fts_get_match_string(fts) == match_string
            self.check(self.vector_query_set_field_name(request, b"text"))
            self.check(self.vector_query_set_topk(request, k))
            self.check(self.vector_query_set_fts(request, fts))
            self.check(self.vector_query_set_include_vector(request, False))
            fields = (CP * 3)(b"document_id", b"entity_id", b"file_id")
            self.check(self.vector_query_set_output_fields(request, fields, len(fields)))
            docs, count = PP(), N()
            self.check(self.collection_query(collection, request, REF(docs), REF(count)))
            result = []
            try:
                for i in range(count.value):
                    doc = docs[i]
                    doc_id = self.text(doc, b"document_id")
                    assert self.doc_get_pk_pointer(doc).decode() == doc_id
                    score = self.doc_get_score(doc)
                    assert math.isfinite(score)
                    result.append({
                        "native_rank": i + 1, "score": score, "document_id": doc_id,
                        "entity_id": self.text(doc, b"entity_id"), "file_id": self.number(doc, b"file_id"),
                    })
            finally:
                self.docs_free(docs, count.value)
        finally:
            self.vector_query_destroy(request)
            self.fts_destroy(fts)
        assert len(result) <= k and len({r["document_id"] for r in result}) == len(result)
        # For one model collection zg sorts the returned native records this way.
        # It does not reselect the documents tied at the native cutoff.
        return sorted(result, key=lambda row: (-row["score"], row["document_id"]))


def row_details(rows, entities):
    result = []
    for rank, row in enumerate(rows, 1):
        parent = entities[row["entity_id"]]
        assert parent["file_id"] == row["file_id"]
        result.append({"rank": rank, **row, **parent})
    return result


def rank_comparison(rows, baseline, k):
    left, right = rows[:k], baseline[:k]
    left_ids = [r["document_id"] for r in left]
    right_ids = [r["document_id"] for r in right]
    scores_equal = [r["score"] for r in left] == [r["score"] for r in right]
    return {"same_order": left_ids == right_ids, "equal_scores_by_rank": scores_equal,
            "id_overlap": len(set(left_ids) & set(right_ids)), "returned": len(left)}


def collect_query(api, collection, task, entities, owners):
    query = task["query"]
    primary = api.search(collection, query, 200)
    replay = api.search(collection, query, 200)
    direct = {str(k): api.search(collection, query, k) for k in (10, 50, 100)}
    extended = api.search(collection, query, 400)
    for rows in [primary, replay, *direct.values(), extended]:
        for row in rows:
            assert owners[row["document_id"]] == row["entity_id"]
            assert entities[row["entity_id"]]["file_id"] == row["file_id"]
    # A larger native request independently checks short results before scoring.
    assert len(primary) == min(200, len(extended))
    for k, rows in direct.items():
        assert len(rows) == min(int(k), len(extended))
    comparisons = {k: rank_comparison(rows, primary, int(k)) for k, rows in direct.items()}
    ties = {}
    for k in (10, 50, 100, 200):
        if len(extended) > k and extended[k - 1]["score"] == extended[k]["score"]:
            tied = [i for i, row in enumerate(extended, 1) if row["score"] == extended[k]["score"]]
            ties[str(k)] = [tied[0], tied[-1]]
    audit = {
        "rows": len(primary),
        "replay_200": rank_comparison(replay, primary, 200),
        "replay_includes_native_positions_equal": replay == primary,
        "direct_k_vs_200_prefix": comparisons,
        "extended_400_returned": len(extended),
        "extended_400_vs_200_prefix": rank_comparison(extended, primary, 200),
        "extended_400_tie_ranges_crossing_k": ties,
    }
    result = {name: task[name] for name in ("key", "group", "suite", "revision", "query")}
    result.update(ranking_unit="fragment", limit=200, exhausted=len(primary) < 200,
                  rows=row_details(primary, entities),
                  direct_k_rows={k: row_details(rows, entities) for k, rows in direct.items()},
                  audit=audit)
    if replay != primary:
        result["replay_rows"] = row_details(replay, entities)
    return result


def collect(args):
    tasks = read(args.tasks)["tasks"]
    (group, suite, revision), = {(t["group"], t["suite"], t["revision"]) for t in tasks}
    assert len(tasks) == len({t["key"] for t in tasks})
    index = args.index
    manifest = read(index.parent / "manifest.json")
    schema = read(index / "schema.json")
    descriptor = manifest["index"]["descriptor"]
    embedding, = schema["embeddings"]
    assert embedding == descriptor["defaultEmbeddingModel"]
    model = "/".join(embedding["model"][k] for k in ("provider", "name"))
    assert schema["fts"] == descriptor["fts"] == {"tokenizer": "jieba", "filters": ["lowercase"], "extraParams": {}}
    fragment_dir, = index.glob("fragments_*")
    assert any(fragment_dir.glob("*/fts.*.rocksdb")), fragment_dir

    api = FtsNative(args.library)
    entities, states, incomplete = inventory(api, index)
    assert not incomplete, incomplete
    queries = {}
    with api.collection(fragment_dir) as collection:
        owners = {}
        for doc in api.documents(collection, [b"entity_id", b"file_id"]):
            doc_id = api.doc_get_pk_pointer(doc).decode()
            owner = api.text(doc, b"entity_id")
            assert doc_id not in owners and entities[owner]["file_id"] == api.number(doc, b"file_id")
            owners[doc_id] = owner
        assert owners
        digest = hashlib.sha256()
        for doc_id in sorted(owners):
            digest.update(doc_id.encode() + b"\n")
        live_hash = digest.hexdigest()
        for task in tasks:
            key = task["key"]
            vector = read(args.ranks / key / "audit.json")
            assert vector["model"] == model and vector["dimension"] == embedding["dimension"], key
            assert vector["index_generation"] == manifest["storageGeneration"], key
            assert vector["index_version"] == manifest["indexVersion"], key
            assert vector["live_ids_sha256"] == live_hash and vector["fragments"] == len(owners), key
            assert not vector["incomplete_files"] and vector["stored_file_states"] == states, key
            result = collect_query(api, collection, task, entities, owners)
            save(args.out / key / "raw.json", result)
            assert result["audit"]["replay_includes_native_positions_equal"], f"{key}: top-200 replay drift"
            queries[key] = result["audit"]
            print(f"{key}: {len(result['rows'])} native FTS fragments", flush=True)

    save(args.out / "audits" / (group + ".json"), {
        "group": group, "suite": suite, "revision": revision,
        "model": model, "max_input_tokens": embedding["maxInputTokens"],
        "live_fragments": len(owners), "live_ids_sha256": live_hash,
        "index_generation": manifest["storageGeneration"], "index_version": manifest["indexVersion"],
        "fragment_collection": fragment_dir.name, "fts": schema["fts"],
        "library_sha256": hashlib.sha256(args.library.read_bytes()).hexdigest(),
        "queries": queries,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("tasks", "index", "library", "ranks", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    collect(parser.parse_args())
