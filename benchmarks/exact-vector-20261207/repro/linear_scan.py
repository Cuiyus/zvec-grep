"""Exhaustive retrieval with the same native zvec library as zg, using a captured zg query."""
import argparse
import collections
import contextlib
import ctypes as C
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import struct

P, CP, I, B, F, N = C.c_void_p, C.c_char_p, C.c_int, C.c_bool, C.c_float, C.c_size_t
PP, SP = C.POINTER(P), C.POINTER(CP)
REF = C.byref


class Native:
    def __init__(self, path):
        lib = C.CDLL(str(path))
        self.library = lib
        def bind(name, result, *args):
            fn = getattr(lib, "zvec_" + name)
            fn.restype, fn.argtypes = result, args
            setattr(self, name, fn)
        bind("initialize", I, P)
        bind("get_last_error", I, PP)
        bind("free", None, P)
        bind("collection_options_create", P)
        bind("collection_options_destroy", None, P)
        bind("collection_options_set_read_only", I, P, B)
        bind("collection_open", I, CP, P, PP)
        bind("collection_close", I, P)
        bind("iterator_options_create", P)
        bind("iterator_options_destroy", None, P)
        bind("iterator_options_set_output_fields", I, P, SP, N)
        bind("iterator_options_set_include_vector", I, P, B)
        bind("collection_create_iterator", I, P, P, PP)
        bind("doc_iterator_next", I, P, PP)
        bind("doc_iterator_close", None, P)
        bind("doc_destroy", None, P)
        bind("doc_get_score", F, P)
        bind("doc_get_pk_pointer", CP, P)
        bind("doc_get_field_value_basic", I, P, CP, I, P, N)
        bind("doc_get_field_value_pointer", I, P, CP, I, PP, C.POINTER(N))
        bind("doc_has_field_value", B, P, CP)
        bind("vector_query_create", P)
        bind("vector_query_destroy", None, P)
        bind("vector_query_set_topk", I, P, I)
        bind("vector_query_set_field_name", I, P, CP)
        bind("vector_query_set_query_vector", I, P, P, N)
        bind("vector_query_set_filter", I, P, CP)
        bind("vector_query_set_include_vector", I, P, B)
        bind("vector_query_set_output_fields", I, P, SP, N)
        bind("query_params_hnsw_create", P, I, F, B, B)
        bind("query_params_hnsw_get_is_linear", B, P)
        bind("vector_query_set_hnsw_params", I, P, P)
        bind("collection_query", I, P, P, C.POINTER(PP), C.POINTER(N))
        bind("docs_free", None, PP, N)
        self.check(self.initialize(None))

    def check(self, rc):
        if rc:
            message = P()
            self.get_last_error(REF(message))
            detail = C.string_at(message).decode() if message else ""
            self.free(message)
            raise RuntimeError(f"zvec {rc}: {detail}")

    @contextlib.contextmanager
    def collection(self, path):
        options, collection = self.collection_options_create(), P()
        try:
            self.check(self.collection_options_set_read_only(options, True))
            self.check(self.collection_open(os.fsencode(path), options, REF(collection)))
        finally:
            self.collection_options_destroy(options)
        try:
            yield collection
        finally:
            self.check(self.collection_close(collection))

    def documents(self, collection, fields, vector=False):
        options, iterator = self.iterator_options_create(), P()
        try:
            field_array = (CP * len(fields))(*fields)
            self.check(self.iterator_options_set_output_fields(options, field_array, len(fields)))
            self.check(self.iterator_options_set_include_vector(options, vector))
            self.check(self.collection_create_iterator(collection, options, REF(iterator)))
        finally:
            self.iterator_options_destroy(options)
        try:
            while True:
                doc = P()
                self.check(self.doc_iterator_next(iterator, REF(doc)))
                if not doc:
                    break
                try:
                    yield doc
                finally:
                    self.doc_destroy(doc)
        finally:
            self.doc_iterator_close(iterator)

    def text(self, doc, field):
        if not self.doc_has_field_value(doc, field):
            return None
        value, size = P(), N()
        self.check(self.doc_get_field_value_pointer(doc, field, 2, REF(value), REF(size)))
        return C.string_at(value).decode()

    def number(self, doc, field):
        value = C.c_uint32()
        self.check(self.doc_get_field_value_basic(doc, field, 6, REF(value), C.sizeof(value)))
        return value.value

    def linear(self, collection, packed, limit, where):
        query = self.vector_query_create()
        try:
            self.check(self.vector_query_set_field_name(query, b"embedding"))
            self.check(self.vector_query_set_query_vector(query, packed, len(packed)))
            self.check(self.vector_query_set_topk(query, limit))
            self.check(self.vector_query_set_include_vector(query, False))
            self.check(self.vector_query_set_output_fields(query, (CP * 1)(b"file_id"), 1))
            if where:
                self.check(self.vector_query_set_filter(query, where.encode()))
            params = self.query_params_hnsw_create(200, 0., True, False)
            if not self.query_params_hnsw_get_is_linear(params):
                raise ValueError("zvec failed to set is_linear")
            self.check(self.vector_query_set_hnsw_params(query, params))
            rows, count = PP(), N()
            self.check(self.collection_query(collection, query, REF(rows), REF(count)))
            try:
                return [(self.doc_get_pk_pointer(rows[i]).decode(), self.doc_get_score(rows[i]))
                        for i in range(count.value)]
            finally:
                self.docs_free(rows, count.value)
        finally:
            self.vector_query_destroy(query)


def inventory(api, index):
    paths, states, incomplete = {}, collections.Counter(), []
    with api.collection(index / "files") as files:
        for doc in api.documents(files, [b"payload", b"relative_path"]):
            record = json.loads(api.text(doc, b"payload"))
            path = api.text(doc, b"relative_path")
            paths[record["id"]] = path
            kind = record["index_status"]["kind"]
            states[kind] += 1
            if kind not in {"indexed", "skipped"}:
                incomplete.append({"path":path, "state":kind})
    entities = {}
    with api.collection(index / "entities") as collection:
        for doc in api.documents(collection, [b"payload", b"metadata"]):
            data = json.loads(api.text(doc, b"payload"))
            r = data["source_range"]
            metadata = json.loads(api.text(doc, b"metadata") or "{}")
            start, end = r.get("start_line"), r.get("end_line")
            if start and end and end > start and r["end_byte_column"] == 0:
                end -= 1
            entities[data["id"]] = {
                "path": paths[data["file_id"]], "symbol": metadata.get("symbol_name"),
                "file_id": data["file_id"], "start_line": start, "end_line": end,
                "start_byte": r.get("start_byte_offset", r.get("start_offset")),
                "end_byte": r.get("end_byte_offset", r.get("end_offset")),
            }
    return entities, dict(states), incomplete


def partitions(by_file, maximum):
    total = sum(by_file.values())
    if total <= maximum:
        return [(None, total)]
    batches, start, stop, count = [], None, None, 0
    for file_id, n in sorted(by_file.items()):
        if n > maximum:
            raise ValueError(f"file {file_id} alone exceeds zvec topk limit")
        if count + n > maximum:
            batches.append((f"file_id >= {start} AND file_id <= {stop}", count))
            start, count = None, 0
        if start is None:
            start = file_id
        stop, count = file_id, count+n
    batches.append((f"file_id >= {start} AND file_id <= {stop}", count))
    return batches


def boundary_ties(scored):
    ties = {}
    for k in (10, 50, 200):
        if len(scored) > k and scored[k-1][1] == scored[k][1]:
            distance = scored[k-1][1]
            start = next(i for i, row in enumerate(scored, 1) if row[1] == distance)
            finish = len(scored)-next(i for i, row in enumerate(reversed(scored)) if row[1] == distance)
            ties[str(k)] = [start, finish]
    return ties


def fp16_query(values):
    # Deserialize to zg's f32 first so FP16 midpoint rounding matches f16::from_f32.
    fp32 = struct.unpack(f"={len(values)}f", struct.pack(f"={len(values)}f", *values))
    return struct.pack(f"={len(values)}e", *fp32)


def write_rows(path, scored, owners, entities):
    with gzip.open(path, "wt", compresslevel=2, encoding="utf-8") as output:
        for rank, (doc, score) in enumerate(scored, 1):
            owner = owners[doc]
            row = dict(rank=rank, score=score, document_id=doc, entity_id=owner, **entities[owner])
            output.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def run(args):
    index = Path(args.index)
    manifest = json.loads((index.parent / "manifest.json").read_text())
    info = manifest["index"]["descriptor"]["defaultEmbeddingModel"]
    model = "/".join(info["model"][k] for k in ("provider", "name"))
    traces = [json.loads(row) for row in Path(args.trace).read_text().splitlines() if row]
    if not traces or any(t["model"] != model or t["filter"] is not None for t in traces):
        raise ValueError("expected a trace for the index model and an unfiltered vector route")
    q = traces[0]["vector"]
    if len(q) != info["dimension"] or any(t["vector"] != q for t in traces):
        raise ValueError("traces must refer to one query of the index's dimension")
    if not all(map(math.isfinite, q)) or info["metric"] != "cosine":
        raise ValueError("expected finite cosine query")
    packed = fp16_query(q)
    api = Native(Path(args.library))
    entities, file_states, incomplete = inventory(api, index)
    collection_dir, = index.glob("fragments_*")
    owners, by_file, result = {}, collections.Counter(), []
    with api.collection(collection_dir) as collection:
        for doc in api.documents(collection, [b"entity_id", b"file_id"]):
            doc_id, owner = api.doc_get_pk_pointer(doc).decode(), api.text(doc, b"entity_id")
            file_id = api.number(doc, b"file_id")
            if doc_id in owners or entities[owner]["file_id"] != file_id:
                raise ValueError("fragment identity or file ownership mismatch")
            owners[doc_id] = owner
            by_file[file_id] += 1
        shards = partitions(by_file, args.shard)
        for where, size in shards:
            scored = api.linear(collection, packed, size, where)
            if len(scored) != size or not all(math.isfinite(x[1]) for x in scored):
                raise ValueError(f"incomplete native linear scan {len(scored)} / {size}")
            if any(a[1] > b[1] for a, b in zip(scored, scored[1:])):
                raise ValueError("zvec cosine results are not ordered by ascending distance")
            result.extend(scored)
        if len(result) != len(owners) or {doc for doc, _ in result} != owners.keys():
            raise ValueError("global linear result IDs differ from live projection inventory")
        result.sort(key=lambda row: (row[1],row[0]))
        # Reissue a short unfiltered native query; ties may contain different document IDs.
        k = min(50, len(result))
        check = api.linear(collection, packed, k, None)
        if [score for _, score in result[:k]] != [score for _, score in check]:
            raise ValueError("global exact top-50 differs from independent zvec linear top-50")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_rows(out / "linear.jsonl.gz", result, owners, entities)
    for t in traces:
        for h in t["hnsw"]:
            if owners[h["document_id"]] != h["entity_id"]:
                raise ValueError("trace/index HNSW ownership mismatch")
        write_rows(out / f"hnsw-{t['depth']}.jsonl.gz",
                   [(h["document_id"], h["score"]) for h in t["hnsw"]], owners, entities)
    digest = hashlib.sha256()
    for doc_id in sorted(owners):
        digest.update(doc_id.encode() + b"\n")
    audit = dict(model=model, metric=info["metric"], dimension=len(q),
                 index_generation=manifest["storageGeneration"], index_version=manifest["indexVersion"],
                 storage="FP16", score="native cosine distance ascending", tie_break="document_id",
                 query_fp16_sha256=hashlib.sha256(packed).hexdigest(),
                 is_linear=True, linear_flag_verified=True, top50_distances_verified=k,
                 native_shards=shards, live_ids_sha256=digest.hexdigest(),
                 fragments=len(owners), entities=len(set(owners.values())), indexed_files=len(by_file),
                 canonical_entities=len(entities), stored_file_states=file_states,
                 incomplete_files=incomplete,
                 boundary_ties=boundary_ties(result),
                 hnsw_depths=[t["depth"] for t in traces],
                 hnsw_returned={t["depth"]:len(t["hnsw"]) for t in traces})
    (out / "audit.json").write_text(json.dumps(audit, indent=2) + "\n")
    print(json.dumps(audit), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ["library", "index", "trace", "out"]:
        p.add_argument("--" + flag, required=True)
    p.add_argument("--shard", type=int, default=50000)
    args = p.parse_args()
    if not 1 <= args.shard <= 100000:
        p.error("--shard must be between 1 and 100000")
    run(args)
