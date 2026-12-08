import assert from 'node:assert/strict';
import { mkdir,readFile,readdir,writeFile } from 'node:fs/promises';
import { join } from 'node:path';

// Read one score.mjs result per JSON file in INPUT_DIR (subfolders allowed).
const [manifest,input,output]=process.argv.slice(2);
assert(output,'Usage: node combine.mjs TASKS_JSON INPUT_DIR OUTPUT_DIR');
const tasks=JSON.parse(await readFile(manifest)).tasks;
const expected=new Map(tasks.map(t=>[t.key,t]));
const results=[];
async function readResults(dir) {
  for(const name of await readdir(dir,{withFileTypes:true})) {
    const p=join(dir,name.name);
    if(name.isDirectory()) { await readResults(p);continue; }
    if(!name.name.endsWith('.json')) continue;
    const r=JSON.parse(await readFile(p));
    if(!r.method || !r.targets) continue;
    const t=expected.get(r.key);
    assert(t && r.query===t.query && r.repository===t.repository && r.revision===t.revision,r.key);
    assert.equal(r.targets.length,t.entity_targets.length+t.file_targets.length);
    results.push(r);
  }
}
await readResults(input);
assert(results.length,'no query results');
const byQuery=new Map();
const groupKeys=new Map();
for(const r of results){
  const group=JSON.stringify([r.model,r.method,r.suite]);
  const key=JSON.stringify([group,r.key]);
  assert(!byQuery.has(key),'duplicate '+key);
  byQuery.set(key,r);groupKeys.set(group,r);
}
const avg=values=>values.length?values.reduce((a,b)=>a+b,0)/values.length:null;
const median=values=>{
  const v=[...values].sort((a,b)=>a-b);
  if(!v.length)return null;
  const a=Math.floor((v.length-1)/2), b=Math.ceil((v.length-1)/2);
  return Number.isFinite(v[b])?(v[a]+v[b])/2:null;
};
const summary=[];
for(const [group,meta] of groupKeys){
  for(const level of ['entity','file']) {
    const officialFile=meta.suite==='sweqa' && level==='file' && meta.file_eligibility==='formal';
    for(const cohort of officialFile?['formal']:['reviewed',...(meta.suite==='sweqa'?['disputed','all']:[])]){
    const plan=tasks.filter(t=>t.suite===meta.suite &&
      (officialFile? t.file_eligibility==='formal':cohort==='all'||(cohort==='disputed')===(t.eligibility==='disputed')));
    const observed=plan.map(t=>byQuery.get(JSON.stringify([group,t.key]))).filter(Boolean);
    const missing_queries=plan.filter(t=>!byQuery.has(JSON.stringify([group,t.key]))).map(t=>t.key);
    if(!observed.length)continue;
    for(const rankField of ['fragment_rank','entity_rank']){
      const targetLists=observed.map(r=>r.targets.filter(t=>t.level===level));
      const targets=targetLists.flat();
      const firstRanks=targetLists.map(ts=>Math.min(...ts.map(t=>t[rankField]??Infinity)));
      const ambiguous=targets.filter(t=>t.status==='ambiguous');
      const result={model:meta.model,method:meta.method,suite:meta.suite,cohort,level,rank_field:rankField,
        planned_queries:plan.length,observed_queries:observed.length,missing_queries,target_count:targets.length,
        ambiguous_target_count:ambiguous.length,no_searchable_cover:targets.filter(t=>t.status==='no_searchable_cover').length,
        unreturned_prefix:targets.filter(t=>t.status==='outside_returned_prefix').length,
        queries_without_observed_first_hit:firstRanks.filter(x=>!Number.isFinite(x)).length,
        median_first_rank_observed_only:median(firstRanks.filter(Number.isFinite)),
        median_first_rank:meta.method==='exact' && !ambiguous.length?median(firstRanks):null,
        cutoffs:{}};
      for(const k of [10,50,200]){
        const definite=t=>t[rankField]!==null && t[rankField]<=k;
        const possibleField='first_possible_'+rankField;
        const uncertain=t=>!definite(t) && t[possibleField]!==null && t[possibleField]<=k;
        const h=targetLists.map(ts=>ts.filter(definite).length), hit=h.filter(Boolean).length;
        const n=h.reduce((a,b)=>a+b,0);
        const uncertainTargets=targets.filter(uncertain).length;
        const uncertainQueries=targetLists.filter((ts,i)=>!h[i] && ts.some(uncertain)).length;
        // A truncated HNSW run is observable only within its actual returned prefix.
        const measured=meta.method==='exact'||observed.every(r=>(rankField==='fragment_rank'?r.fragment_count:r.entity_count)>=k);
        result.cutoffs[k]={measured,hit_queries:measured?hit:null,found_targets:measured?n:null,
          hit:measured&&!uncertainQueries?hit/observed.length:null,
          micro_recall:measured&&!uncertainTargets?n/targets.length:null,
          macro_recall:measured&&!uncertainTargets?avg(h.map((nh,i)=>nh/targetLists[i].length)):null};
      }
      summary.push(result);
    }
    }
  }
}
const cells=value=>'"'+String(value??'').replaceAll('"','""')+'"';
function csv(headers,rows){ return [headers,...rows].map(row=>row.map(cells).join(',')).join('\n')+'\n';}
const targetColumns=['suite','key','task_id','eligibility','query','model','method','level','id','path','symbol','start_line','end_line','status','fragment_rank','entity_rank','distance'];
const targetRows=[];
const queryRows=[];
for(const r of results.sort((a,b)=>(a.key+' '+a.model+' '+a.method).localeCompare(b.key+' '+b.model+' '+b.method))){
  for(const t of r.targets){
    const row={...r,...t,eligibility:t.level==='file'?(r.file_eligibility??r.eligibility):r.eligibility,distance:t.best_candidate?.distance};
    targetRows.push(targetColumns.map(f=>row[f]));
  }
  for(const level of ['entity','file']){
    const ts=r.targets.filter(t=>t.level===level);
    const ranks=field=>ts.map(t=>t[field]).filter(Number.isFinite);
    const first=field=>{const xs=ranks(field); return xs.length?Math.min(...xs):null};
    queryRows.push([r.suite,r.key,r.task_id,level==='file'?(r.file_eligibility??r.eligibility):r.eligibility,r.query,r.model,r.method,level,ts.length,r.fragment_count,r.entity_count,
      first('fragment_rank'),first('entity_rank'),ranks('fragment_rank').filter(v=>v<=10).length,
      ranks('fragment_rank').filter(v=>v<=50).length,ts.filter(t=>t.status==='no_searchable_cover').length]);
  }
}
await mkdir(output,{recursive:true});
await writeFile(join(output,'summary.json'),JSON.stringify(summary,null,2)+'\n');
await writeFile(join(output,'targets.csv'),csv(targetColumns,targetRows));
await writeFile(join(output,'queries.csv'),csv(['suite','key','task_id','eligibility','query','model','method','level','targets','fragments','distinct_entities','first_fragment_rank','first_entity_rank','found_fragments_at_10','found_fragments_at_50','no_searchable_cover'],queryRows));
console.log(results.length+' runs; '+queryRows.length+' per-query/level rows; '+targetRows.length+' per-target rows');
