import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { createReadStream } from 'node:fs';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import { createGunzip } from 'node:zlib';

export async function loadMatcher(checkout, hashes) {
  const path=resolve(checkout,'benchmarks/zg-retrieval/metrics/entities.mjs');
  const { entityMatch }=await import(pathToFileURL(path));
  assert.equal(createHash('sha256').update(await readFile(path)).digest('hex'),hashes['metrics/entities.mjs']);
  return entityMatch;
}

export async function score({task,rows,method,expectedRows,entityMatch,model}) {
  assert(['exact','hnsw'].includes(method));
  assert(Number.isInteger(expectedRows) && (method==='exact'?expectedRows>0:expectedRows>=0));
  const files=new Set(), seenEntities=new Map(), seenFragments=new Set();
  const top_fragments=[], top_entities=[];
  const relevant=new Map();
  for (const level of ['file','entity']) {
    for (const target of task[level+'_targets']) {
      if (!relevant.has(target.path)) relevant.set(target.path,[]);
      const result={...target,level,fragment_rank:null,entity_rank:null,status:null,
        first_possible_fragment_rank:null,first_possible_entity_rank:null,best_candidate:null};
      relevant.get(target.path).push(result);
    }
  }
  let count=0;
  for await (const r of rows) {
    assert.equal(r.rank,++count,'fragment ranks must be consecutive');
    assert.equal(typeof r.path,'string');
    assert(r.path.length && !r.path.startsWith('/') && !r.path.startsWith('./'),r.path);
    const documentId=r.document_id ?? r.fragment_id;
    assert(documentId!=null && !seenFragments.has(documentId),'missing or duplicate fragment ID');
    seenFragments.add(documentId);
    assert(r.entity_id!=null, 'missing entity ID');
    // A parser-local ordinal may repeat across files.
    const entityKey=JSON.stringify([r.path,r.entity_id]);
    const firstEntity=!seenEntities.has(entityKey);
    if (!firstEntity && r.rank>10) continue;
    if (firstEntity) seenEntities.set(entityKey,seenEntities.size+1);
    files.add(r.path);
    const candidate={fragment_rank:r.rank,entity_rank:seenEntities.get(entityKey),
      document_id:documentId,entity_id:r.entity_id,path:r.path,symbol:r.symbol??null,
      start_line:r.start_line??null,end_line:r.end_line??null,
      start_byte:r.start_byte??null,end_byte:r.end_byte??null,
      distance:r.distance??r.score??null,score:r.score??null};
    if (r.rank<=10) top_fragments.push(candidate);
    if (!firstEntity) continue;
    if (top_entities.length<10) top_entities.push(candidate);
    if (!relevant.has(r.path)) continue;
    const offset=task.source_byte_offsets[r.path]??0;
    const hasLines=Number.isSafeInteger(r.start_line)&&Number.isSafeInteger(r.end_line);
    const hasBytes=Number.isSafeInteger(r.start_byte)&&Number.isSafeInteger(r.end_byte);
    const item={path:r.path,range:hasLines?{kind:'text',start_line:r.start_line,end_line:r.end_line}:null,
      source_bytes:hasBytes?{start_byte:r.start_byte+offset,end_byte:r.end_byte+offset}:null};
    if (hasLines) assert(r.start_line>=1 && r.end_line>=r.start_line);
    for (const target of relevant.get(r.path)) {
      if (target.fragment_rank!=null) continue;
      const match=target.level==='file'?{hits:[target.id],possible:[]}:entityMatch(item,[target],task.use_bytes);
      if (match.hits.length) {
        target.fragment_rank=r.rank;
        target.entity_rank=seenEntities.size;
        target.best_candidate=candidate;
      } else if (match.possible.length && target.first_possible_fragment_rank==null) {
        target.first_possible_fragment_rank=r.rank;
        target.first_possible_entity_rank=seenEntities.size;
      }
    }
  }
  assert.equal(count,expectedRows,'rank dump length disagrees with independent count');
  assert(count>=seenEntities.size);
  const targets=[...relevant.values()].flat();
  for (const target of targets) {
    target.status = target.first_possible_fragment_rank!=null?'ambiguous':
      target.fragment_rank!=null?'hit':method==='exact'?'no_searchable_cover':'outside_returned_prefix';
  }
  return {model,method,suite:task.suite,key:task.key,task_id:task.task_id,query:task.query,group:task.group,
    eligibility:task.eligibility,file_eligibility:task.file_eligibility??task.eligibility,file_gold:task.file_gold??null,
    repository:task.repository,revision:task.revision,
    fragment_count:count,entity_count:seenEntities.size,file_count:files.size,targets,top_fragments,top_entities};
}

export async function* jsonRows(path) {
  const source=createReadStream(path);
  const stream=path.endsWith('.gz')?source.pipe(createGunzip()):source;
  for await (const line of createInterface({input:stream,crlfDelay:Infinity})) yield JSON.parse(line);
}
if (process.argv[1] && import.meta.url===pathToFileURL(resolve(process.argv[1])).href) {
  const [checkout,manifest,key,model,method,expected,input,output]=process.argv.slice(2);
  assert(output,'Usage: node score.mjs ZG_CHECKOUT TASKS_JSON KEY MODEL exact|hnsw EXPECTED_COUNT RAW_JSONL[.gz] OUTPUT_JSON');
  const data=JSON.parse(await readFile(manifest));
  const task=data.tasks.find(t=>t.key===key);
  assert(task,'unknown query key '+key);
  const entityMatch=await loadMatcher(checkout,data.source_hashes);
  const result=await score({task,rows:jsonRows(input),method,expectedRows:Number(expected),model,entityMatch});
  await writeFile(output,JSON.stringify(result,null,2)+'\n');
}
