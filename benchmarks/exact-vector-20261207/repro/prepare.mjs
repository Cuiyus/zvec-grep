import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

// node prepare.mjs ZG_CHECKOUT SWE_CORPORA QUARRY_CORPORA OUTPUT_JSON
const [checkout, sweRoot, quarryRoot, output, fileLabels='accepted-files'] = process.argv.slice(2);
assert(['accepted-files','qa-pairs'].includes(fileLabels));
assert(output, 'Usage: node prepare.mjs ZG_CHECKOUT SWE_CORPORA QUARRY_CORPORA OUTPUT_JSON');
const base = resolve(checkout, 'benchmarks/zg-retrieval');
const mod = rel => import(pathToFileURL(join(base, rel)));
const { loadSuite, validateQaGoldSources, validateGoldSources } = await mod('core/suite.mjs');
const { indexSelectionArguments } = await mod('engines/zg/run.mjs');
const { validatePilotGold, verifyPilotGoldSources, indexedSourceOffsets, pilotQaTargets } = await mod('expansion/gold.mjs');
const { PILOT_SUITES } = await mod('expansion/config.mjs');
const hash = b => createHash('sha256').update(b).digest('hex');
const json = async rel => JSON.parse(await readFile(join(base, rel)));
const git = (dir, ...args) => execFileSync('git', ['--no-optional-locks', '-C', dir, ...args], {encoding:'utf8'}).trim();
const q = await loadSuite({embedding:'local'});
const tasks = [];
const checked = new Set();
function verifyCheckout(root, sha) {
  if (checked.has(root)) return;
  assert.equal(git(root, 'rev-parse', 'HEAD'), sha, root);
  assert.equal(git(root, 'status', '--porcelain', '--untracked-files=all', '--', '.', ':(exclude).zvec-grep'), '', root);
  checked.add(root);
}
function targets(pair, symbolLookup = {}) {
  const file_targets = pair.file_targets.map(({id,path})=>({id,path}));
  const entity_targets = pair.entity_targets.map(({id,path,symbol,start_line,end_line,start_byte,end_byte})=>
    ({id,path,symbol:symbol ?? symbolLookup[id],start_line,end_line,start_byte,end_byte}));
  return {file_targets,entity_targets};
}
for (const t of q.lock.tasks) {
  const pair = q.qa_pairs[t.task_id];
  const group = t.repository.replaceAll('/', '__');
  const root = resolve(sweRoot, group);
  verifyCheckout(root,t.repository_commit);
  await validateQaGoldSources(root,[t],q.qa_pairs);
  await validateGoldSources(root,[t],q.gold);
  for (const target of pair.entity_targets) {
    const bytes = await readFile(join(root,target.path));
    assert.equal(hash(bytes.subarray(target.start_byte,target.end_byte)),target.definition_sha256,target.id);
  }
  const levels=targets(pair);
  if(fileLabels==='accepted-files'){
    assert.equal(q.gold[t.task_id].status,'reviewed');
    levels.file_targets=q.file_gold[t.task_id].targets.map(({path})=>({id:path,path}));
  }
  tasks.push({suite:'sweqa',key:'sweqa-'+t.task_slug,task_id:t.task_id,query:t.query,
    repository:t.repository,revision:t.repository_commit,group,corpus_root:root,
    eligibility:pair.scoring_eligible?'formal':pair.diagnostic_eligible?'diagnostic':'disputed',
    ...(fileLabels==='accepted-files'?{file_eligibility:'formal',file_gold:'sweqa20-accepted-files-v1'}:{}),
    index_args:indexSelectionArguments(q.protocol),use_bytes:false,source_byte_offsets:{},...levels});
}
const lockRel = 'expansion/data/'+PILOT_SUITES.quarry.lockFile;
const lock = await json(lockRel), gold = await json('expansion/gold/quarry.json');
validatePilotGold(gold,lock,await readFile(join(base,lockRel)));
for (const [i,t] of lock.tasks.entries()) {
  const group = 'task-'+(i+1);
  const root = resolve(quarryRoot,t.repository.replaceAll('/','__')+'__'+group);
  verifyCheckout(root,t.revision);
  const files = await verifyPilotGoldSources(gold,{root,tasks:[t]});
  const entry = gold.tasks[t.id];
  assert.equal(entry.unresolved.length,0);
  const symbols = Object.fromEntries(t.positive_units.map(u=>[u.unit_key,u.fqmn]));
  tasks.push({suite:'quarry',key:'quarry-'+String(i+1).padStart(2,'0'),task_id:t.id,query:t.query,
    repository:t.repository,revision:t.revision,group,corpus_root:root,eligibility:'diagnostic',file_eligibility:'diagnostic',file_gold:'quarry20-preimage-unique-files',
    index_args:['--max-filesize','1000000','--iglob','*.'+PILOT_SUITES.quarry.fileExtensions[t.language]],
    use_bytes:true,source_byte_offsets:indexedSourceOffsets(files),...targets(pilotQaTargets(entry),symbols)});
}
const hashes = {};
for (const file of ['data/source.lock.json','data/queries.jsonl','gold/qa-pairs-v1.json','gold/files-v1.json','configs/protocol.json',
    lockRel,'expansion/gold/quarry.json','metrics/entities.mjs','metrics/gold-stages.mjs']) {
  hashes[file] = hash(await readFile(join(base,file)));
}
assert.equal(tasks.length,40);
assert.equal(new Set(tasks.map(t=>t.key)).size,tasks.length);
await writeFile(output,JSON.stringify({schema_version:1,sweqa_file_labels:fileLabels,source_hashes:hashes,tasks},null,2)+'\n');
console.log('Verified',tasks.length,'queries and gold sources in',checked.size,'pinned checkouts.');
