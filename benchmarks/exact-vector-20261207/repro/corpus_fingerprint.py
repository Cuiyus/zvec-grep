"""Check the persisted arguments to zg's fragment renderer independently of zvec IDs."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from linear_scan import Native


def sha(value):
    return hashlib.sha256(value).hexdigest()


def digest(*items):
    payload = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha(payload.encode("utf-8"))


def folded(records):
    # Every row is one fixed-width binary SHA-256. Multiplicity is significant.
    return sha(b"".join(sorted(bytes.fromhex(r) for r in records)))


def selected_content(content, selector):
    if selector["kind"] == "full":
        return content
    if selector["kind"] != "byte":
        raise ValueError(f"unexpected text fragment selector: {selector}")
    lo, hi = selector["start_offset"], selector["end_offset"]
    if not (0 <= lo <= hi <= len(content)):
        raise ValueError("fragment selector is outside its owner")
    result = content[lo:hi]
    result.decode("utf-8")  # Rust slice_text requires codepoint-aligned boundaries.
    return result


def expected_lexical(meta, selected):
    fields = {
        "code": ("symbol_name", "scope", "signature", "documentation"),
        "markdown": ("heading", "scope"),
        None: (),
    }[meta.get("kind")]
    prefix = "".join(meta[k]+"\n" for k in fields if meta.get(k) is not None)
    return (prefix.encode()+selected+b"\n").replace(b"\x00", b" ")


def fingerprint(args):
    api = Native(args.library)
    index, workspace = args.index, args.index.parent.parent
    manifest = json.loads((index.parent/"manifest.json").read_text())
    files, by_path = {}, {}
    with api.collection(index/"files") as col:
        for doc in api.documents(col, [b"payload", b"relative_path"]):
            data = json.loads(api.text(doc, b"payload"))
            path = api.text(doc, b"relative_path")
            state = data["index_status"]["kind"]
            original = data["snapshot"].get("content_hash")
            if path is None or path in by_path or data["id"] in files:
                raise ValueError("missing or duplicate relative file identity")
            if state == "indexed" and original is None:
                raise ValueError(f"missing indexed source hash: {path}")
            if original is not None and sha((workspace/path).read_bytes()) != original:
                raise ValueError(f"source checkout differs from indexed snapshot: {path}")
            files[data["id"]] = path
            by_path[path] = dict(source_sha256=original, state=state, entities=[], fragments=[])
    expected = {}
    with api.collection(index/"entities") as col:
        for doc in api.documents(col, [b"payload", b"metadata"]):
            entity = json.loads(api.text(doc, b"payload"))
            meta = json.loads(api.text(doc, b"metadata") or "null")
            path = files[entity["file_id"]]
            file_info = by_path[path]
            body = entity["content"]
            if body["kind"] not in ("code", "text"):
                raise ValueError(f"unsupported content kind in code benchmark: {body['kind']}")
            content = body["value"].encode()
            owner = digest(path, entity["source_range"], entity.get("source_map"),
                           body["kind"], sha(content), meta)
            file_info["entities"].append(owner)
            for fragment in entity["fragments"]:
                selected = selected_content(content, fragment["range"])
                # The function vector_content_for_fragment(content, metadata, max_chars)
                # receives the exact selected Content, owner metadata, and file-wide
                # budget derived from the decoded source and the model input limit.
                parts = digest(file_info["source_sha256"], owner, fragment["range"],
                               body["kind"], sha(selected), meta)
                if fragment["id"] in expected:
                    raise ValueError("duplicate canonical fragment ID")
                lexical_sha = sha(expected_lexical(meta or {}, selected))
                expected[fragment["id"]] = (entity["id"], entity["file_id"], parts, lexical_sha)
    projected = set()
    collection_dir, = index.glob("fragments_*")
    with api.collection(collection_dir) as col:
        for doc in api.documents(col, [b"entity_id", b"file_id", b"text"]):
            fragment = api.doc_get_pk_pointer(doc).decode()
            owner, fid, parts, expected_lexical_sha = expected[fragment]
            if (fragment in projected or owner != api.text(doc, b"entity_id")
                    or fid != api.number(doc, b"file_id")):
                raise ValueError("duplicate or incorrectly owned projection")
            actual_lexical_sha = sha(api.text(doc, b"text").encode())
            if expected_lexical_sha != actual_lexical_sha:
                raise ValueError(f"lexical text inconsistent with canonical content: {files[fid]}")
            projected.add(fragment)
            by_path[files[fid]]["fragments"].append(digest(parts, actual_lexical_sha))
    states = Counter(x["state"] for x in by_path.values())
    file_keys, entity_keys, fragments = [], [], []
    per_file = {}
    for path, row in sorted(by_path.items()):
        file_keys.append(digest(path, row["state"], row["source_sha256"]))
        entity_keys.extend(row["entities"])
        fragments.extend(row["fragments"])
        per_file[path] = dict(state=row["state"], source_sha256=row["source_sha256"],
                              entities=len(row["entities"]), fragments=len(row["fragments"]),
                              fragment_sha256=folded(row["fragments"]))
    catalogs = dict(files=folded(file_keys), entities=folded(entity_keys), fragments=folded(fragments))
    info = manifest["index"]["descriptor"]["defaultEmbeddingModel"]
    limit = info["maxInputTokens"]
    data = dict(schema=1, algorithm="sha256 sorted multiset of canonical JSON row hashes",
                model=info["model"]["provider"]+"/"+info["model"]["name"],
                storage_generation=manifest["storageGeneration"], index_version=manifest["indexVersion"],
                chunk_policy="model_default", max_input_tokens=limit,
                model_default_input_sha256=digest(1, "chunk_policy=model_default", limit, catalogs),
                fingerprints=catalogs, stored_files=len(file_keys), file_states=dict(states),
                entities=len(entity_keys), canonical_fragments=len(expected), live_fragments=len(fragments),
                unprojected_canonical=len(expected.keys()-projected),
                verified_lexical_rows=len(projected), files=per_file)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"))+"\n")
    print(args.output.name, len(fragments), data["model_default_input_sha256"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("index", "library", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    fingerprint(parser.parse_args())
