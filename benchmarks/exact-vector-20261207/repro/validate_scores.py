"""Cross-check native linear search with an independent FP64 cosine calculation."""
import argparse
import ctypes as C
import gzip
import json
import math
from pathlib import Path
import statistics
import struct

from linear_scan import Native, P, N, REF, fp16_query


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("index", "trace", "library", "linear", "output"):
        p.add_argument("--" + arg, required=True, type=Path)
    args = p.parse_args()
    api = Native(args.library)
    query = json.loads(args.trace.read_text().splitlines()[0])["vector"]
    fmt = f"={len(query)}e"
    query = struct.unpack(fmt, fp16_query(query))
    norm = math.sqrt(sum(x*x for x in query))
    with gzip.open(args.linear, "rt") as f:
        raw = {r["document_id"]:r["score"] for r in map(json.loads, f)}
    independent, errors = [], []
    with api.collection(next(args.index.glob("fragments_*"))) as coll:
        for doc in api.documents(coll, [b"file_id"], True):
            vec, size = P(), N()
            api.check(api.doc_get_field_value_pointer(doc, b"embedding", 22, REF(vec), REF(size)))
            row = struct.unpack(fmt, C.string_at(vec, size.value))
            doc_id = api.doc_get_pk_pointer(doc).decode()
            denom = norm*math.sqrt(sum(x*x for x in row))
            if not denom:
                continue
            dist = 1. - sum(x*y for x,y in zip(query, row))/denom
            independent.append((dist, doc_id))
            errors.append(abs(raw[doc_id]-dist))
    rank = sorted(independent)
    k = min(50, len(rank))
    retained = {doc for _,doc in independent}
    native = sorted((d,id) for id,d in raw.items() if id in retained)
    overlap = len({id for _, id in native[:k]} & {id for _, id in rank[:k]})
    record = dict(fragments=len(raw), validated=len(errors), zero_norm=len(raw)-len(errors),
                  mean_abs_error=statistics.mean(errors), max_abs_error=max(errors),
                  k=k, topk_overlap=overlap)
    args.output.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record))


if __name__ == "__main__":
    main()
