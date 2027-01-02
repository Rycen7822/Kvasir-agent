import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { test, type TestContext } from 'node:test';
import { access, chmod, mkdtemp, mkdir, readdir, readFile, rm, symlink, utimes, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { ExtensionAPI, ExtensionCommandContext, ToolCallEvent, TurnEndEvent } from '@earendil-works/pi-coding-agent';
import { Backend, type Payload } from '../src/backend.ts';
import { registerKvasir } from '../src/extension.ts';
import { ResearchCycle, gitArchiveToDir, sanitizeExtractedTree, stageCleanResetWorkspace } from '../src/research/cycle.ts';
import { CycleStore, metaReviewNotice, stagnationNotice } from '../src/research/store.ts';
import type { Worker } from '../src/research/worker.ts';

class RecordedBackend extends Backend {
  runs = new Map<string, Payload>();
  keys = new Map<string, string>();
  stops: string[] = [];
  override async call(name: string, args: Payload) {
    if (name === 'ka_research_status') return args.run_id ? {ok:true, ...this.runs.get(args.run_id)} : {ok:true, runs:[]};
    assert.equal(name, 'ka_experiment'); assert.equal(args.action, 'stop');
    this.stops.push(args.run_id); this.runs.set(args.run_id, {run_id:args.run_id, status:'cancelled'});
    return {ok:true, run_id:args.run_id, status:'cancelled'};
  }
  override async lookup(_project: string, key: string) { return {ok:true, run:this.runs.get(this.keys.get(key) || '') || null}; }
}
const reply = (text: string) => ({text, evidence:'Original selected source line.', usage:{input:3, output:2}});
function boundary() { return {message:{role:'assistant',content:[{type:'toolCall',name:'ka_research_step'}]},messageEntryId:'assistant-entry'} as TurnEndEvent; }
async function setup(t: TestContext, worker: Worker) {
  const project=await mkdtemp(join(tmpdir(),'kvasir-cycle-'));
  let active=['read','bash','ka_experiment'];
  const pi={getAllTools:()=>[{name:'read'}],getActiveTools:()=>active,setActiveTools:(tools:string[])=>{active=[...tools];},sendMessage:()=>{}} as unknown as ExtensionAPI;
  const ctx={cwd:project,sessionManager:{getSessionFile:()=>'/session/main.jsonl'}} as unknown as ExtensionCommandContext;
  const backend=new RecordedBackend(); const cycle=new ResearchCycle(pi,backend,worker);
  t.after(async()=>{await cycle.shutdown();await rm(project,{recursive:true,force:true});});
  return {project,ctx,backend,cycle,active:()=>active};
}

test('each decision retains constraints and real handovers while replacing old conversation history',async t=>{
  let investigations=0;
  const {cycle,ctx,active}=await setup(t,async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory: inspect the original result once.');
    investigations++; await mkdir(options.sessionDir!,{recursive:true});
    return reply('Full negative result: hypothesis inconclusive; no improvement measured.');
  });
  await cycle.start(ctx,'Preserve dataset A',{rounds:3,minutes:5,launches:2});
  assert.deepEqual(active(),['ka_research_step','read']);
  const marker={role:'custom',customType:'kvasir-research-start'};
  const first=cycle.context([{role:'user',content:'OLD_HISTORY'},marker]);
  assert.ok(!JSON.stringify(first).includes('OLD_HISTORY'));
  await cycle.input({source:'interactive',text:'Also preserve seed 7'});
  await cycle.beforeStart({messageType:'user'},ctx);
  await cycle.decision('execute','Inspect the frozen candidate only',ctx);
  const checkpoint=await cycle.boundary(boundary(),ctx);
  const text=JSON.stringify(checkpoint);
  assert.ok(text.includes('Full negative result'));assert.ok(text.includes('Also preserve seed 7'));
  assert.equal(checkpoint?.continue,true);assert.equal(investigations,1);
  const completed=await cycle.decision('finish','No improvement is a valid result.',ctx);
  assert.equal(completed.status,'completed');assert.deepEqual(active(),['read','bash','ka_experiment']);
  assert.equal(await readFile(completed.report_path!,'utf8'),'No improvement is a valid result.');
});

test('pause waits for the current investigation, then restores ordinary tools',async t=>{
  let started!:()=>void, release!:()=>void;
  const begun=new Promise<void>(resolve=>{started=resolve;});
  const pending=new Promise<void>(resolve=>{release=resolve;});
  const {cycle,ctx,active}=await setup(t,async role=>{
    if(role==='executor'){started();await pending;}
    return reply('Complete handover');
  });
  await cycle.start(ctx,'Bounded task',{rounds:3,minutes:5,launches:1});
  const investigation=cycle.decision('execute','One investigation',ctx);await begun;
  await cycle.pause();assert.equal(cycle.active,true);release();await investigation;
  await cycle.boundary(boundary(),ctx);
  assert.equal(cycle.status().status,'paused');assert.deepEqual(active(),['read','bash','ka_experiment']);
});

test('stop cancels the executor and cleans up only owned experiment identities',async t=>{
  let started!:()=>void;const begun=new Promise<void>(resolve=>{started=resolve;});
  const fixture=await setup(t,async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory');
    const args={project:fixture.project,idempotency_key:`${fixture.cycle.store!.state.id}-run`};
    await options.tracker!.before(args);
    fixture.backend.runs.set('owned',{run_id:'owned',status:'running'});
    fixture.backend.runs.set('unrelated',{run_id:'unrelated',status:'running'});
    await options.tracker!.after(args,{ok:true,run_id:'owned'});started();
    await new Promise<void>((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('Cancelled')),{once:true}));
    return reply('Unreachable');
  });
  await fixture.cycle.start(fixture.ctx,'Stop task',{rounds:3,minutes:5,launches:1});
  const investigation=fixture.cycle.decision('execute','Run once',fixture.ctx);await begun;
  await fixture.cycle.stop();const result=await investigation;
  assert.equal(result.outcome,'partial');assert.equal(fixture.cycle.status().status,'stopped');
  assert.ok(fixture.backend.stops.length>0);assert.ok(fixture.backend.stops.every(id=>id==='owned'));
  assert.equal(fixture.backend.runs.get('unrelated')?.status,'running');
  assert.deepEqual(fixture.active(),['read','bash','ka_experiment']);
});

test('resume recovers a pre-saved launch outside project summaries without rerunning it',async t=>{
  let executors=0;
  const {cycle,ctx,project,backend}=await setup(t,async role=>{if(role==='executor')executors++;return reply('Inspect recovered state before acting.');});
  const store=await CycleStore.create(project,'Original constraints',{rounds:3,minutes:5,launches:1},['read']);
  store.state.status='interrupted';store.state.phase='executing';store.state.round=1;store.state.launches=1;
  const key=`${store.state.id}-original`;store.state.requests=[{key}];await store.save();await store.release();
  backend.keys.set(key,'old-run');backend.runs.set('old-run',{run_id:'old-run',status:'completed',metrics:{score:0.2}});
  await cycle.resume(ctx,store.state.id);
  assert.equal(cycle.store!.state.requests[0].runId,'old-run');assert.equal(executors,0);
  assert.equal(cycle.store!.state.round,1);assert.equal(cycle.store!.state.deadline,store.state.deadline);
  assert.ok((await readFile(join(cycle.store!.directory,cycle.store!.state.observation!),'utf8')).includes('old-run'));
});

test('launch retries reuse one budget identity and new requests cannot exceed the limit',async t=>{
  const fixture=await setup(t,async(role,_prompt,options)=>{
    if(role==='critic')return reply('Advisory');
    const args={project:fixture.project,idempotency_key:`${fixture.cycle.store!.state.id}-same`};
    await options.tracker!.before(args);await options.tracker!.before(args);
    await assert.rejects(options.tracker!.before({...args,idempotency_key:`${fixture.cycle.store!.state.id}-new`}),/budget exhausted/);
    return reply('No run was started by the failed service request.');
  });
  await fixture.cycle.start(fixture.ctx,'Bound launch count',{rounds:3,minutes:5,launches:1});
  await fixture.cycle.decision('execute','Attempt one request',fixture.ctx);
  assert.equal(fixture.cycle.store!.state.launches,1);assert.equal(fixture.cycle.store!.state.requests.length,1);
  fixture.cycle.store!.state.deadline=Date.now()-1;await fixture.cycle.boundary(boundary(),fixture.ctx);
  assert.equal(fixture.cycle.status().status,'limited');
});

test('a handover write failure interrupts instead of leaving research tools stuck active',async t=>{
  const {cycle,ctx,active}=await setup(t,async(role,_prompt,options)=>{
    if(role==='executor')await mkdir(join(options.sessionDir!,'../result.md'),{recursive:true});
    return reply('Full reply');
  });
  await cycle.start(ctx,'File failure',{rounds:3,minutes:5,launches:1});
  await assert.rejects(cycle.decision('execute','Save handover',ctx));
  assert.equal(cycle.status().status,'interrupted');assert.deepEqual(active(),['read','bash','ka_experiment']);
});

test('cycle state has one writer and rejects corrupted state and escaping paths',async t=>{
  const {project}=await setup(t,async()=>reply('Unused'));
  const store=await CycleStore.create(project,'Task',{rounds:1,minutes:1,launches:1},['read']);
  const second=await CycleStore.load(project,store.state.id);
  await assert.rejects(second.acquire(),/already owned/);
  await assert.rejects(store.file('../outside','invalid'),/Invalid research path/);
  await store.release();await second.acquire();await second.release();
  store.state.maxRounds=0;await store.save();
  await assert.rejects(CycleStore.load(project,store.state.id),/Invalid research state/);
});


test('provider failure interrupts without inventing a missing-decision error or retrying',async t=>{
  const {cycle,ctx,active}=await setup(t,async()=>reply('Advisory'));
  await cycle.start(ctx,'A bounded task',{rounds:3,minutes:5,launches:1});
  const event={message:{role:'assistant',content:[],stopReason:'error',errorMessage:'Provider request timed out'},messageEntryId:'failed-entry'} as unknown as TurnEndEvent;
  await cycle.boundary(event,ctx);
  assert.equal(cycle.status().status,'interrupted');assert.equal(cycle.store!.state.error,'Provider request timed out');
  assert.equal(cycle.store!.state.round,0);assert.deepEqual(active(),['read','bash','ka_experiment']);
});

test('cross-round ledger, incumbent protection, stagnation warning, read-only git summary, and Selected Evidence curation',async t=>{
  let criticPrompt='';
  const {cycle,ctx,project}=await setup(t,async(role,prompt)=>{
    if(role==='critic'){
      criticPrompt=prompt;
      return {
        text:'Advisory assessment.\n\n## Selected Evidence\n- `src/model.py:1-2` — core gate implementation\n- `../escape.txt` — must be rejected\n',
        evidence:'NOISY_FALLBACK_READ',
        usage:{input:4,output:3},
      };
    }
    return reply('Measured gate ablation on proxy split.');
  });
  await mkdir(join(project,'src'),{recursive:true});
  await writeFile(join(project,'src/model.py'),'LINE_ONE_GATE = True\nLINE_TWO_SCALE = 1.0\nLINE_THREE_TAIL = 0\n');
  execFileSync('git',['init','-q'],{cwd:project});
  execFileSync('git',['config','user.email','test@example.com'],{cwd:project});
  execFileSync('git',['config','user.name','Test'],{cwd:project});
  execFileSync('git',['add','src/model.py'],{cwd:project});
  execFileSync('git',['commit','-q','-m','baseline'],{cwd:project});
  await writeFile(join(project,'src/model.py'),'LINE_ONE_GATE = True\nLINE_TWO_SCALE = 0.25\nLINE_THREE_TAIL = 0\n');

  await cycle.start(ctx,'Improve RMT write gate',{rounds:4,minutes:5,launches:2});
  const obs1=await readFile(join(cycle.store!.directory,cycle.store!.state.observation!),'utf8');
  assert.ok(obs1.includes('LINE_ONE_GATE = True'));
  assert.ok(obs1.includes('LINE_TWO_SCALE = 0.25'));
  assert.ok(!obs1.includes('LINE_THREE_TAIL'));
  assert.ok(!obs1.includes('NOISY_FALLBACK_READ'));
  assert.ok(obs1.includes('HEAD:') && obs1.includes('src/model.py'));
  assert.ok(criticPrompt.includes('Read-only Git workspace summary'));

  await cycle.decision('execute','Test per-cell write gate',ctx,undefined,{direction:'write-gate',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Tune write gate init',ctx,undefined,{
    direction:'write-gate',intent:'refine_incumbent',
    incumbent:{summary:'Per-cell write gate',metric:'proxy_nll=2.98',candidatePath:'src/model.py'},
  });
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Minor lr tweak on write gate',ctx,undefined,{direction:'write-gate',intent:'refine_incumbent'});
  await cycle.boundary(boundary(),ctx);

  const ledger=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledger.includes('Per-cell write gate'));
  assert.ok(ledger.includes('Stagnation notice: 2 consecutive rounds stayed in direction "write-gate"'));
  assert.equal(cycle.store!.state.incumbent?.round,1);
  assert.ok(cycle.store!.state.incumbent?.gitRef);

  const completed=await cycle.decision('finish','Completed with verified incumbent.',ctx);
  const report=await readFile(completed.report_path!,'utf8');
  assert.ok(report.includes('## Final incumbent'));
  assert.ok(report.includes('proxy_nll=2.98'));
});

test('frozen contract, scope-narrowed incumbent guard, supplement/pivot caps across resume, anti-relabeling stagnation, and negative_result recall',async t=>{
  const {cycle,ctx,project}=await setup(t,async role=>reply(role==='critic'?'Advisory critique.':'Evaluated round.'));
  await mkdir(join(project,'Kvasir-agent','research'),{recursive:true});
  await writeFile(join(project,'Kvasir-agent','research','index.json'),JSON.stringify({
    schema_version:1,
    entries:[{record_id:'neg-a',kind:'negative_result',title:'Method A failed',run_ids:['r_1'],summary:'Method A lost to Baseline X at equal budget'}],
  }));

  await cycle.start(ctx,'Beat Baseline X',{rounds:6,minutes:5,launches:2},{
    primaryPrediction:'Method A beats Baseline X by >=1.0',
    strongestComparator:'Baseline X',
    pivotPolicy:'allow_alternatives',
    maxPivots:1,
    maxSupplementsPerDirection:1,
    backupDirections:['method-b'],
  });
  const obs1=await readFile(join(cycle.store!.directory,cycle.store!.state.observation!),'utf8');
  assert.ok(obs1.includes('Frozen Target Contract'));
  assert.ok(obs1.includes('Known Refuted / Negative Results') && obs1.includes('neg-a'));

  await assert.rejects(
    cycle.decision('execute','Try promoting subset win',ctx,undefined,{
      direction:'method-a',scopeStatus:'narrowed_diagnostic',incumbent:{summary:'Subset win'},
    }),
    /narrowed_diagnostic/,
  );

  // Round 1: supplement on method-a + non-incumbent diagnostic lead.
  await cycle.decision('execute','Fair budget supplement on method-a',ctx,undefined,{
    direction:'method-a',intent:'discriminate',decision:'supplement',scopeStatus:'narrowed_diagnostic',
    diagnosticLead:{summary:'Low-label subset +2.1',scope:'subset-a'},
  });
  await cycle.boundary(boundary(),ctx);
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.equal(cycle.store!.state.diagnosticLeads?.length,1);

  // Round 2: second supplement on same direction rejected; relabeling without pivot triggers stagnation.
  await assert.rejects(
    cycle.decision('execute','Second supplement on method-a',ctx,undefined,{direction:'method-a',decision:'supplement'}),
    /Supplement budget exhausted/,
  );
  await cycle.decision('execute','Relabeled direction without pivot',ctx,undefined,{
    direction:'method-a-subset',intent:'explore_new',decision:'continue',scopeStatus:'narrowed_diagnostic',
  });
  await cycle.boundary(boundary(),ctx);
  const ledger2=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledger2.includes('without a counted pivot'));

  // Round 3: valid pivot to method-b persists across pause/resume; second pivot rejected.
  await cycle.decision('execute','Pivot to backup method-b',ctx,undefined,{
    direction:'method-b',intent:'explore_new',decision:'pivot',scopeStatus:'original',
  });
  await cycle.boundary(boundary(),ctx);
  assert.equal(cycle.store!.state.pivotsUsed,1);

  const cid=cycle.store!.state.id;
  await cycle.pause();
  await cycle.resume(ctx,cid);
  assert.equal(cycle.store!.state.pivotsUsed,1);
  await assert.rejects(
    cycle.decision('execute','Second pivot to method-c',ctx,undefined,{direction:'method-c',decision:'pivot'}),
    /Pivot budget exhausted/,
  );
  const fin=await cycle.decision('finish','Stopped cleanly after pivot cap.',ctx);
  const report=await readFile(fin.report_path!,'utf8');
  assert.ok(report.includes('## Frozen Target Contract'));
  assert.ok(report.includes('## Diagnostic leads (non-incumbent)'));

  // fixed_method policy blocks even first pivot.
  await cycle.start(ctx,'Replicate fixed method',{rounds:2,minutes:5,launches:1},{pivotPolicy:'fixed_method'});
  await assert.rejects(
    cycle.decision('execute','Attempt pivot',ctx,undefined,{direction:'alt',decision:'pivot'}),
    /pivot_policy='fixed_method'/,
  );
});

test('meta_review_notice flags consecutive refine_incumbent even with incumbent bumps and triggers at >=50% budget',async t=>{
  const {cycle,ctx,project}=await setup(t,async role=>reply(role==='critic'?'Advisory critique.':'Completed round.'));
  await cycle.start(ctx,'Improve model',{rounds:6,minutes:60,launches:8});
  assert.equal((cycle.status() as any).meta_review_notice,undefined);

  // Round 1: refine_incumbent (<50% budget, streak=1) -> silent.
  await cycle.decision('execute','LR tweak 1',ctx,undefined,{direction:'base',intent:'refine_incumbent'});
  await cycle.boundary(boundary(),ctx);
  assert.equal((cycle.status() as any).meta_review_notice,undefined);

  // Round 2: promote round-1 incumbent and launch a second refine_incumbent -> fires even with incumbent update.
  await cycle.decision('execute','Cosine schedule tweak',ctx,undefined,{
    direction:'base',intent:'refine_incumbent',incumbent:{summary:'Base + LR tweak',metric:'0.81'},
  });
  await cycle.boundary(boundary(),ctx);
  const notice2=(cycle.status() as any).meta_review_notice as string|undefined;
  assert.ok(notice2 && notice2.includes('2 consecutive refine_incumbent rounds'));
  const obs3=await readFile(join(cycle.store!.directory,cycle.store!.state.observation!),'utf8');
  assert.ok(obs3.includes('Meta-review notice') && obs3.includes('2 consecutive refine_incumbent rounds'));
  const ledger2=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(!ledger2.includes('Stagnation notice'));

  // Round 3: promote round-2 incumbent and switch to explore_new -> refine streak resets, >=50% rounds triggers.
  await cycle.decision('execute','Structural arch test',ctx,undefined,{
    direction:'arch-v2',intent:'explore_new',incumbent:{summary:'Base + cosine',metric:'0.815'},
  });
  await cycle.boundary(boundary(),ctx);
  const notice3=(cycle.status() as any).meta_review_notice as string|undefined;
  assert.ok(notice3 && notice3.includes('rounds 3/6') && !notice3.includes('consecutive refine_incumbent'));

  // Legacy state without startedAt still loads cleanly.
  const cid=cycle.store!.state.id;
  await cycle.pause();
  const statePath=join(project,'Kvasir-agent','research','cycles',cid,'state.json');
  const raw=JSON.parse(await readFile(statePath,'utf8'));
  delete raw.startedAt;
  await writeFile(statePath,JSON.stringify(raw,null,2));
  const loaded=await CycleStore.load(project,cid);
  assert.equal(loaded.state.startedAt,undefined);
});

test('clean_reset stages stripped incumbent workspace, isolates executor context, retains negative_result tombstones and stretch_target, and logs ledger/result',async t=>{
  const executorPrompts:string[]=[];
  const executorOptions:Array<{workDir?:string;cleanReset?:boolean}>=[];
  const exists=(p:string)=>access(p).then(()=>true,()=>false);

  const {cycle,ctx,project}=await setup(t,async(role,prompt,options)=>{
    if(role==='critic') return reply('Advisory: prior sweeps stalled; consider clean_reset.');
    executorPrompts.push(prompt);
    executorOptions.push({workDir:options.workDir,cleanReset:options.cleanReset});
    return reply(
      executorPrompts.length===1
        ? 'PRIOR_VERBOSE_HANDOVER_NARRATIVE: simulated annealing lr=0.01 sweep plateaued at 920 cycles.'
        : 'Structural kernel rewrite reached 860 cycles in clean workspace.',
    );
  });

  await mkdir(join(project,'src'),{recursive:true});
  await writeFile(join(project,'src/model.py'),'MODEL_VERSION = "committed"\n');
  await writeFile(join(project,'nohup.out'),'committed noisy log\n');
  execFileSync('git',['init','-q'],{cwd:project});
  execFileSync('git',['config','user.email','test@example.com'],{cwd:project});
  execFileSync('git',['config','user.name','Test'],{cwd:project});
  execFileSync('git',['add','src/model.py','nohup.out'],{cwd:project});
  execFileSync('git',['commit','-q','-m','baseline'],{cwd:project});

  // Dirty untracked sweep scripts, ledger logs, and hidden agent memory files.
  await writeFile(join(project,'sweep_sa.py'),'for temp in [0.9, 0.95]: pass\n');
  await writeFile(join(project,'results.tsv'),'run\tcycles\n1\t940\n');
  await mkdir(join(project,'.claude'),{recursive:true});
  await writeFile(join(project,'.claude/memory.md'),'ALWAYS_USE_SIMULATED_ANNEALING\n');
  await mkdir(join(project,'Kvasir-agent','research'),{recursive:true});
  await writeFile(join(project,'Kvasir-agent','research','index.json'),JSON.stringify({
    schema_version:1,
    entries:[{
      record_id:'neg-sa-grid',
      kind:'negative_result',
      title:'SA schedule sweep failed',
      run_ids:['r_sa_1'],
      summary:'Simulated annealing cooling schedule sweep stalled at 940 cycles',
    }],
  }));

  await cycle.start(ctx,'Minimize kernel cycles',{rounds:4,minutes:5,launches:2});

  // Validation rejects empty/overlong stretchTarget and leading-dash gitRef without advancing round.
  await assert.rejects(
    cycle.decision('execute','Try reset',ctx,undefined,{cleanReset:true,stretchTarget:'   '}),
    /stretch_target/,
  );
  await assert.rejects(
    cycle.decision('execute','Try reset',ctx,undefined,{cleanReset:true,stretchTarget:'x'.repeat(161)}),
    /stretch_target/,
  );
  await assert.rejects(
    cycle.decision('execute','Try reset',ctx,undefined,{
      cleanReset:true,
      incumbent:{summary:'Bad ref',gitRef:'--exec=evil'},
    }),
    /Invalid incumbent gitRef/,
  );
  assert.equal(cycle.store!.state.round,0);

  // Round 1: clean_reset stages clean-work stripped of .git, untracked sweep scripts, results.tsv, .claude, and committed nohup.out.
  const res1=await cycle.decision('execute','Design a fresh structural algorithm from clean incumbent code.',ctx,undefined,{
    direction:'arch-reset',
    intent:'explore_new',
    cleanReset:true,
    stretchTarget:'cycles < 880',
  });
  const cleanWork1=join(cycle.store!.directory,'rounds/0001/clean-work');
  assert.equal(await readFile(join(cleanWork1,'src/model.py'),'utf8'),'MODEL_VERSION = "committed"\n');
  assert.equal(await exists(join(cleanWork1,'.git')),false);
  assert.equal(await exists(join(cleanWork1,'sweep_sa.py')),false);
  assert.equal(await exists(join(cleanWork1,'results.tsv')),false);
  assert.equal(await exists(join(cleanWork1,'.claude')),false);
  assert.equal(await exists(join(cleanWork1,'nohup.out')),false);
  // Main project tree remains untouched.
  assert.equal(await exists(join(project,'sweep_sa.py')),true);

  assert.equal(executorOptions[0].cleanReset,true);
  assert.equal(executorOptions[0].workDir,cleanWork1);
  assert.ok(executorPrompts[0].includes('Clean-Artifact Structural Reset'));
  assert.ok(executorPrompts[0].includes('cycles < 880'));
  assert.ok(executorPrompts[0].includes('neg-sa-grid'));
  assert.ok(executorPrompts[0].includes('Simulated annealing cooling schedule sweep stalled at 940 cycles'));

  const ledger1=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledger1.includes('[clean_reset]'));
  assert.ok(ledger1.includes('target=cycles < 880'));
  const result1=await readFile(res1.result_path!,'utf8');
  assert.ok(result1.includes(`Clean-reset workspace: ${cleanWork1}`));

  // Round 2: verify prior round verbose handover & incumbent narrative do NOT leak into clean-reset executor prompt,
  // while uncommitted verified edits to incumbent.candidatePath are overlaid onto clean-work.
  await cycle.boundary(boundary(),ctx);
  await writeFile(join(project,'src/model.py'),'MODEL_VERSION = "incumbent-uncommitted"\n');
  await cycle.decision('execute','Explore second structural family cleanly.',ctx,undefined,{
    direction:'arch-reset-2',
    intent:'explore_new',
    cleanReset:true,
    stretchTarget:'cycles < 850',
    incumbent:{summary:'INCUMBENT_NARRATIVE_BELIEF: keep SA alpha=0.98',candidatePath:'src/model.py'},
  });
  const cleanWork2=join(cycle.store!.directory,'rounds/0002/clean-work');
  assert.equal(await readFile(join(cleanWork2,'src/model.py'),'utf8'),'MODEL_VERSION = "incumbent-uncommitted"\n');
  assert.equal(await exists(join(cleanWork2,'.git')),false);
  assert.equal(await exists(join(cleanWork2,'sweep_sa.py')),false);
  assert.equal(await exists(join(cleanWork2,'results.tsv')),false);
  assert.equal(await exists(join(cleanWork2,'.claude')),false);
  assert.equal(executorOptions[1].cleanReset,true);
  assert.equal(executorOptions[1].workDir,cleanWork2);
  assert.ok(executorPrompts[1].includes('Clean-Artifact Structural Reset'));
  assert.ok(executorPrompts[1].includes('cycles < 850'));
  assert.ok(executorPrompts[1].includes('neg-sa-grid'));
  assert.ok(!executorPrompts[1].includes('PRIOR_VERBOSE_HANDOVER_NARRATIVE'));
  assert.ok(!executorPrompts[1].includes('INCUMBENT_NARRATIVE_BELIEF'));

  // Non-git fallback excludes excluded directories/files and never follows escaping symlinks.
  const nonGit=await mkdtemp(join(tmpdir(),'kvasir-nongit-'));
  const outsideSecret=await mkdtemp(join(tmpdir(),'kvasir-outside-'));
  t.after(async()=>{await rm(nonGit,{recursive:true,force:true});await rm(outsideSecret,{recursive:true,force:true});});
  await writeFile(join(outsideSecret,'secret.txt'),'TOP_SECRET');
  await mkdir(join(nonGit,'src','__pycache__'),{recursive:true});
  await writeFile(join(nonGit,'src','algo.py'),'ALGO = 1\n');
  await writeFile(join(nonGit,'src','__pycache__','algo.pyc'),'bytecode');
  await writeFile(join(nonGit,'results.tsv'),'bad');
  await symlink(join(outsideSecret,'secret.txt'),join(nonGit,'escaped.txt'));
  const nonGitDst=join(nonGit,'Kvasir-agent','clean-work');
  const staged=await stageCleanResetWorkspace(nonGit,nonGitDst);
  assert.equal(staged.method,'clean_copy');
  assert.equal(await readFile(join(nonGitDst,'src/algo.py'),'utf8'),'ALGO = 1\n');
  assert.equal(await exists(join(nonGitDst,'results.tsv')),false);
  assert.equal(await exists(join(nonGitDst,'src/__pycache__')),false);
  assert.equal(await exists(join(nonGitDst,'escaped.txt')),false);

  // Stagnation & meta-review notices recommend clean_reset: true when triggered.
  const stag=stagnationNotice([
    {round:1,direction:'sa',intent:'refine_incumbent',outcome:'completed',summary:'r1',result:'r1.md'},
    {round:2,direction:'sa',intent:'refine_incumbent',outcome:'completed',summary:'r2',result:'r2.md'},
  ]);
  assert.ok(stag.includes('clean_reset: true') && stag.includes('stretch_target'));
  const meta=metaReviewNotice({
    ...cycle.store!.state,
    ledger:[
      {round:1,direction:'sa',intent:'refine_incumbent',outcome:'completed',summary:'r1',result:'r1.md'},
      {round:2,direction:'sa',intent:'refine_incumbent',outcome:'completed',summary:'r2',result:'r2.md'},
    ],
  });
  assert.ok(meta.includes('clean_reset: true') && meta.includes('stretch_target'));
});

test('challenge_probe co-evolution notice, inconclusive outcome, and finish claim-map.json with report_sha256',async t=>{
  const {cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory critique.':'Completed probe.'));
  await cycle.start(ctx,'Co-evolve capability and challenge',{rounds:6,minutes:60,launches:8});

  // Round 1 establishes incumbent; rounds 2-3 do not challenge it -> metaReviewNotice suggests challenge_probe.
  await cycle.decision('execute','Baseline probe',ctx,undefined,{direction:'m1',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Second round',ctx,undefined,{
    direction:'m1',intent:'discriminate',incumbent:{summary:'M1 v1',metric:'0.80'},prevOutcome:'established',
  });
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Third round without challenge',ctx,undefined,{direction:'m2',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);
  const noticeBefore=(cycle.status() as any).meta_review_notice as string|undefined;
  assert.ok(noticeBefore && noticeBefore.includes('challenge_probe'));

  // Running a challenge_probe round with inconclusive outcome clears the unchallenged-incumbent reason.
  await cycle.decision('execute','Construct adversarial hard-case for M1 v1',ctx,undefined,{
    direction:'m1',intent:'challenge_probe',prevOutcome:'inconclusive',
  });
  await cycle.boundary(boundary(),ctx);
  const ledgerText=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledgerText.includes('challenge_probe'));
  assert.ok(ledgerText.includes('inconclusive'));

  const fin=await cycle.decision('finish','Honest inconclusive summary after hard-case probe.',ctx);
  assert.equal(fin.status,'completed');
  assert.ok(fin.claim_map_path);
  const claimMap=JSON.parse(await readFile(fin.claim_map_path!,'utf8'));
  const reportText=await readFile(fin.report_path!,'utf8');
  const {createHash}=await import('node:crypto');
  assert.equal(claimMap.report_sha256,createHash('sha256').update(reportText,'utf8').digest('hex'));
  assert.ok(claimMap.claims.some((c:any)=>c.claim_id==='FINAL'));
});

test('registerKvasir tool_call blocks raw read on *.pdf and points to .work/docling/ paper.md when present',async t=>{
  const project=await mkdtemp(join(tmpdir(),'kvasir-pdf-guard-'));
  t.after(async()=>{await rm(project,{recursive:true,force:true});});
  const handlers=new Map<string,(event:any,ctx:any)=>any>();
  const pi={
    registerTool:()=>{},
    registerCommand:()=>{},
    on:(event:string,handler:(event:any,ctx:any)=>any)=>{handlers.set(event,handler);return()=>{};},
    getAllTools:()=>[{name:'read'}],
    getActiveTools:()=>['read'],
    setActiveTools:()=>{},
    sendMessage:()=>{},
  } as unknown as ExtensionAPI;
  const cycle=registerKvasir(pi);
  t.after(async()=>{await cycle.shutdown();});

  const onToolCall=handlers.get('tool_call');
  assert.ok(onToolCall);
  const ctx={cwd:project};

  const blocked=await onToolCall({type:'tool_call',toolCallId:'tc1',toolName:'read',input:{path:'papers/Attention.pdf'}} as ToolCallEvent,ctx);
  assert.equal(blocked?.block,true);
  assert.ok(blocked?.reason?.includes('.work/docling/Attention/paper.md'));

  const parsedMd=join(project,'.work','docling','NLP','Attention','paper.md');
  await mkdir(join(project,'.work','docling','NLP','Attention'),{recursive:true});
  await writeFile(parsedMd,'# Parsed Attention\n');
  const blockedWithHint=await onToolCall({type:'tool_call',toolCallId:'tc2',toolName:'read',input:{path:'papers/ATTENTION.PDF'}} as ToolCallEvent,ctx);
  assert.equal(blockedWithHint?.block,true);
  assert.ok(blockedWithHint?.reason?.includes(parsedMd));

  const allowedMd=await onToolCall({type:'tool_call',toolCallId:'tc3',toolName:'read',input:{path:'papers/notes.md'}} as ToolCallEvent,ctx);
  assert.equal(allowedMd,undefined);

  const allowedBash=await onToolCall({type:'tool_call',toolCallId:'tc4',toolName:'bash',input:{command:'ls papers/Attention.pdf'}} as ToolCallEvent,ctx);
  assert.equal(allowedBash,undefined);
});

test('screening_lead stages without overwriting incumbent and replayed run cannot promote incumbent directly',async t=>{
  const {project,cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory critique.':'Completed work.'));
  await cycle.start(ctx,'Decouple screening lead from confirmed incumbent',{rounds:4,minutes:60,launches:8});

  const replayedRunDir=join(project,'Kvasir-agent','runs','r_replay_1');
  await mkdir(replayedRunDir,{recursive:true});
  await writeFile(join(replayedRunDir,'run.json'),JSON.stringify({
    run_id:'r_replay_1',status:'completed',spec:{result_origin:{kind:'replayed',source_run_id:'r_up_1'}},
  }));

  // Direct incumbent promotion from a replayed run is rejected.
  await assert.rejects(
    cycle.decision('execute','Try promote replayed',ctx,undefined,{
      incumbent:{summary:'Replayed mirage',runId:'r_replay_1'},
    }),
    /cannot promote incumbent directly/,
  );

  // Staging as screening_lead succeeds and renders in ledger without setting incumbent.
  await cycle.decision('execute','Stage screening lead',ctx,undefined,{
    direction:'d1',intent:'explore_new',screeningLead:{summary:'Candidate A',runId:'r_replay_1',metric:'0.91'},
  });
  await cycle.boundary(boundary(),ctx);
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.equal(cycle.store!.state.screeningLead?.runId,'r_replay_1');
  const ledger1=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledger1.includes('Screening lead (unconfirmed)'));

  // Confirmed fresh incumbent clears screeningLead.
  const freshRunDir=join(project,'Kvasir-agent','runs','r_fresh_1');
  await mkdir(freshRunDir,{recursive:true});
  await writeFile(join(freshRunDir,'run.json'),JSON.stringify({
    run_id:'r_fresh_1',status:'completed',spec:{result_origin:{kind:'fresh'}},
  }));
  await cycle.decision('execute','Promote confirmed fresh run',ctx,undefined,{
    direction:'d1',intent:'verify_robustness',incumbent:{summary:'Confirmed A',runId:'r_fresh_1',confirmationRunIds:['r_fresh_1'],metric:'0.90'},
  });
  const finalState=cycle.store!.state;
  assert.equal(finalState.incumbent?.runId,'r_fresh_1');
  assert.equal(finalState.screeningLead,undefined);
});

test('git_archive clean_reset removes escaping and excluded symlinks while keeping safe intra-repo links',async t=>{
  const project=await mkdtemp(join(tmpdir(),'kvasir-git-sym-'));
  const outside=await mkdtemp(join(tmpdir(),'kvasir-git-outside-'));
  t.after(async()=>{await rm(project,{recursive:true,force:true});await rm(outside,{recursive:true,force:true});});
  const exists=(p:string)=>access(p).then(()=>true,()=>false);

  await writeFile(join(outside,'secret.txt'),'TOP_SECRET');
  await mkdir(join(project,'src'),{recursive:true});
  await mkdir(join(project,'a','b'),{recursive:true});
  await writeFile(join(project,'src','good.py'),'VALUE = 42\n');
  await writeFile(join(project,'results.tsv'),'excluded\n');
  await symlink(join(outside,'secret.txt'),join(project,'abs_escape.txt'));
  await symlink('../../outside-secret',join(project,'rel_escape.txt'));
  await symlink('results.tsv',join(project,'excluded_link.tsv'));
  await symlink('../..',join(project,'a','b','up'));
  await symlink('a/b/up/../../../etc/passwd',join(project,'chain_escape.txt'));
  await symlink('src/good.py',join(project,'good_link.py'));

  execFileSync('git',['init','-q'],{cwd:project});
  execFileSync('git',['config','user.email','test@example.com'],{cwd:project});
  execFileSync('git',['config','user.name','Test'],{cwd:project});
  execFileSync('git',['add','.'],{cwd:project});
  execFileSync('git',['commit','-q','-m','with symlinks'],{cwd:project});

  const dst=join(project,'Kvasir-agent','clean-work');
  const staged=await stageCleanResetWorkspace(project,dst);
  assert.equal(staged.method,'git_archive');
  assert.equal(await readFile(join(dst,'src/good.py'),'utf8'),'VALUE = 42\n');
  assert.equal(await readFile(join(dst,'good_link.py'),'utf8'),'VALUE = 42\n');
  assert.equal(await exists(join(dst,'results.tsv')),false);
  assert.equal(await exists(join(dst,'abs_escape.txt')),false);
  assert.equal(await exists(join(dst,'rel_escape.txt')),false);
  assert.equal(await exists(join(dst,'excluded_link.tsv')),false);
  assert.equal(await exists(join(dst,'chain_escape.txt')),false);
});

test('cross-host state.json writes cycle-relative paths, normalizes relative and cycle-rooted absolute paths, and rejects escapes',async t=>{
  const {project,cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory':'Round output body.'));
  await cycle.start(ctx,'Cross-host compatibility',{rounds:4,minutes:10,launches:2},{primaryPrediction:'Beat baseline'});
  await cycle.decision('execute','Round 1 work',ctx,undefined,{direction:'d1',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);

  const cid=cycle.store!.state.id;
  const dir=cycle.store!.directory;
  const statePath=join(dir,'state.json');
  const saved=JSON.parse(await readFile(statePath,'utf8'));
  assert.equal(saved.result,'rounds/0001/result.md');
  assert.equal(saved.observation,'rounds/0002/observation.md');
  assert.equal(saved.ledger[0].result,'rounds/0001/result.md');

  // Preserve frozen contract in task.md across user input updates.
  await cycle.input({source:'interactive',text:'Use seed 11 too'});
  const taskAfterInput=await readFile(join(dir,'task.md'),'utf8');
  assert.ok(taskAfterInput.includes('Use seed 11 too'));
  assert.ok(taskAfterInput.includes('## Frozen Target Contract (Immutable)'));
  assert.ok(taskAfterInput.includes('Beat baseline'));

  await cycle.pause();

  // Legacy Pi state with absolute paths inside cycleDir loads and normalizes cleanly.
  const legacyAbs={
    ...saved,
    status:'paused',
    result:join(dir,'rounds/0001/result.md'),
    observation:join(dir,'rounds/0002/observation.md'),
    ledger:[{...saved.ledger[0],result:join(dir,'rounds/0001/result.md'),artifact:null}],
  };
  await writeFile(statePath,JSON.stringify(legacyAbs,null,2));
  const loadedLegacy=await CycleStore.load(project,cid);
  assert.equal(loadedLegacy.state.result,'rounds/0001/result.md');
  assert.equal(loadedLegacy.state.observation,'rounds/0002/observation.md');
  assert.equal(loadedLegacy.state.ledger![0].result,'rounds/0001/result.md');
  assert.equal(loadedLegacy.state.ledger![0].artifact,undefined);

  // AGY-written relative paths resume and prepareObservation cleanly.
  await writeFile(statePath,JSON.stringify({...saved,status:'paused'},null,2));
  await cycle.resume(ctx,cid);
  const resumedObs=await readFile(join(dir,cycle.store!.state.observation!),'utf8');
  assert.ok(resumedObs.includes('Round output body.'));
  await cycle.pause();

  // Escaping absolute or relative paths are rejected on load.
  await writeFile(statePath,JSON.stringify({...saved,result:'/etc/passwd'},null,2));
  await assert.rejects(CycleStore.load(project,cid),/Invalid research path/);
  await writeFile(statePath,JSON.stringify({...saved,observation:'../outside.md'},null,2));
  await assert.rejects(CycleStore.load(project,cid),/Invalid research path/);
  await writeFile(statePath,JSON.stringify({...saved,ledger:[{...saved.ledger[0],result:'../../escape.md'}]},null,2));
  await assert.rejects(CycleStore.load(project,cid),/Invalid research path/);
});

test('multi-round claim-map persists per-round runIds + confirmationRunIds, supports legacy fallback, treats imported as terminal, and validates run_id',async t=>{
  let roundExec=0;
  const fixture=await setup(t,async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory');
    roundExec++;
    if(roundExec===1){
      const key=`${fixture.cycle.store!.state.id}-r0001-imp`;
      await options.tracker!.before({project:fixture.project,idempotency_key:key});
      fixture.backend.runs.set('run_imp_1',{run_id:'run_imp_1',status:'imported'});
      await options.tracker!.after({project:fixture.project,idempotency_key:key},{ok:true,run_id:'run_imp_1'});
      return reply('Imported baseline run.');
    }
    const key=`${fixture.cycle.store!.state.id}-exp2`;
    await options.tracker!.before({project:fixture.project,idempotency_key:key});
    fixture.backend.runs.set('run_exp_2',{run_id:'run_exp_2',status:'completed'});
    await options.tracker!.after({project:fixture.project,idempotency_key:key},{ok:true,run_id:'run_exp_2'});
    return reply('Executed round 2 experiment.');
  });
  await fixture.cycle.start(fixture.ctx,'Multi-round evidence',{rounds:4,minutes:10,launches:4});

  // Invalid run_id (traversal or bad characters) rejected before reading run.json.
  await assert.rejects(
    fixture.cycle.decision('execute','Bad incumbent id',fixture.ctx,undefined,{
      incumbent:{summary:'Bad',runId:'../escape'},
    }),
    /Invalid run_id/,
  );
  await assert.rejects(
    fixture.cycle.decision('execute','Bad confirm id',fixture.ctx,undefined,{
      incumbent:{summary:'Bad',runId:'run_ok',confirmationRunIds:['good_1','../bad']},
    }),
    /Invalid run_id/,
  );

  // Round 1 launches an "imported" run (must not stall waitRuns or block Round 2 tracker).
  await fixture.cycle.decision('execute','Import baseline',fixture.ctx,undefined,{direction:'d1',intent:'explore_new'});
  await fixture.cycle.boundary(boundary(),fixture.ctx);
  assert.deepEqual(fixture.cycle.store!.state.ledger![0].runIds,['run_imp_1']);

  // Round 2 launches a completed run and finish promotes incumbent with confirmationRunIds.
  await fixture.cycle.decision('execute','Run candidate',fixture.ctx,undefined,{direction:'d2',intent:'explore_new'});
  await fixture.cycle.boundary(boundary(),fixture.ctx);
  assert.deepEqual(fixture.cycle.store!.state.ledger![1].runIds,['run_exp_2']);

  // Simulate legacy ledger entry without persisted runIds on round 1 to verify fallback.
  delete fixture.cycle.store!.state.ledger![0].runIds;

  const fin=await fixture.cycle.decision('finish','Verified multi-round finish.',fixture.ctx,undefined,{
    incumbent:{summary:'Candidate v2',metric:'0.92',runId:'run_exp_2',confirmationRunIds:['run_conf_2a','run_conf_2b']},
  });
  const claimMap=JSON.parse(await readFile(fin.claim_map_path!,'utf8'));
  const byId=new Map<string,any>(claimMap.claims.map((c:any)=>[c.claim_id,c]));
  assert.deepEqual(byId.get('R1').run_ids,['run_imp_1']);
  assert.deepEqual(byId.get('R2').run_ids,['run_exp_2','run_conf_2a','run_conf_2b']);
  assert.deepEqual(byId.get('FINAL').run_ids,['run_imp_1','run_exp_2','run_conf_2a','run_conf_2b']);
});

test('/research start CLI contract overrides take precedence over camelCase contract.json and reject non-object JSON',async t=>{
  const project=await mkdtemp(join(tmpdir(),'kvasir-contract-cli-'));
  t.after(async()=>{await rm(project,{recursive:true,force:true});});
  const commands=new Map<string,{handler:(args:string,ctx:any)=>Promise<void>}>();
  const pi={
    registerTool:()=>{},
    registerCommand:(name:string,def:any)=>{commands.set(name,def);},
    on:()=>()=>{},
    getAllTools:()=>[{name:'read'}],
    getActiveTools:()=>['read'],
    setActiveTools:()=>{},
    sendMessage:()=>{},
  } as unknown as ExtensionAPI;
  const cycle=registerKvasir(pi);
  t.after(async()=>{await cycle.shutdown();});

  const captured:Array<{goal:string;limits:any;contract:any}>=[];
  (cycle as any).start=async(_ctx:any,goal:string,limits:any,contract:any)=>{
    captured.push({goal,limits,contract});
    return {id:'c_0123456789abcdef',status:'active',phase:'deciding',round:0,maxRounds:limits.rounds,launches:0,maxLaunches:limits.launches};
  };
  const notifications:Array<{msg:string;level:string}>=[];
  const ctx={
    cwd:project,
    isIdle:()=>true,
    abort:()=>{},
    sessionManager:{getSessionFile:()=>'/session/main.jsonl'},
    ui:{notify:(msg:string,level:string)=>{notifications.push({msg,level});}},
  };
  const handler=commands.get('research')!.handler;

  await writeFile(join(project,'contract.json'),JSON.stringify({
    primaryPrediction:'Beat baseline by 2%',
    pivotPolicy:'allow_alternatives',
    maxPivots:3,
    maxSupplementsPerDirection:2,
  }));
  await handler('start --contract contract.json --pivot-policy fixed_method --max-pivots 0 --max-supplements 0 Run goal',ctx);
  assert.equal(captured.length,1);
  assert.equal(captured[0].goal,'Run goal');
  assert.deepEqual(captured[0].contract,{
    primaryPrediction:'Beat baseline by 2%',
    pivotPolicy:'fixed_method',
    maxPivots:0,
    maxSupplementsPerDirection:0,
  });

  await writeFile(join(project,'snake.json'),JSON.stringify({
    strongest_comparator:'BaseX',
    pivot_policy:'replication',
    max_pivots:4,
    max_supplements_per_direction:3,
  }));
  await handler('start --contract snake.json --pivot-policy allow_alternatives --max-pivots 1 --max-supplements 0 Snake goal',ctx);
  assert.equal(captured.length,2);
  assert.deepEqual(captured[1].contract,{
    strongestComparator:'BaseX',
    pivotPolicy:'allow_alternatives',
    maxPivots:1,
    maxSupplementsPerDirection:0,
  });

  for (const badJson of ['[]','null','"text"','42']) {
    await writeFile(join(project,'bad.json'),badJson);
    notifications.length=0;
    await handler('start --contract bad.json Bad goal',ctx);
    assert.equal(captured.length,2);
    assert.equal(notifications.at(-1)?.level,'error');
    assert.match(notifications.at(-1)!.msg,/JSON object/);
  }
});

test('CycleStore writer.lock acquires atomically, recovers 0-byte/stale locks safely under race, and release ignores ENOENT',async t=>{
  const {project}=await setup(t,async()=>reply('Unused'));
  const store=await CycleStore.create(project,'Lock test',{rounds:2,minutes:5,launches:1},['read']);
  const lockPath=join(store.directory,'writer.lock');

  // External removal before release() must not throw ENOENT.
  await rm(lockPath);
  await store.release();

  // Backdated 0-byte lock recovers immediately without SyntaxError.
  await writeFile(lockPath,'');
  const past=new Date(Date.now()-10_000);
  await utimes(lockPath,past,past);
  const sCorruptOld=await CycleStore.load(project,store.state.id);
  await sCorruptOld.acquire();
  assert.equal(JSON.parse(await readFile(lockPath,'utf8')).pid,process.pid);
  await sCorruptOld.release();

  // Freshly created 0-byte lock recovers cleanly once grace elapses.
  await writeFile(lockPath,'');
  const sCorruptFresh=await CycleStore.load(project,store.state.id);
  await sCorruptFresh.acquire();
  assert.equal(JSON.parse(await readFile(lockPath,'utf8')).pid,process.pid);
  await sCorruptFresh.release();

  // Concurrent recovery of a stale PID lock grants ownership to exactly one caller and preserves live lock.
  const deadPid=Number(execFileSync(process.execPath,['-e','console.log(process.pid)'],{encoding:'utf8'}).trim());
  await writeFile(lockPath,JSON.stringify({pid:deadPid}));
  const r1=await CycleStore.load(project,store.state.id);
  const r2=await CycleStore.load(project,store.state.id);
  const outcomes=await Promise.allSettled([r1.acquire(),r2.acquire()]);
  const fulfilled=outcomes.filter(o=>o.status==='fulfilled');
  const rejected=outcomes.filter(o=>o.status==='rejected') as PromiseRejectedResult[];
  assert.equal(fulfilled.length,1);
  assert.equal(rejected.length,1);
  assert.match(String(rejected[0].reason),/already owned/);
  assert.equal(JSON.parse(await readFile(lockPath,'utf8')).pid,process.pid);

  const r3=await CycleStore.load(project,store.state.id);
  await assert.rejects(r3.acquire(),/already owned/);
  const winner=outcomes[0].status==='fulfilled'?r1:r2;
  await winner.release();
  const leftover=(await readdir(store.directory)).filter(name=>name.startsWith('writer.lock'));
  assert.deepEqual(leftover,[]);
});

test('clean_reset handles 0o555 read-only dirs without EACCES and gitArchiveToDir waits for SIGKILL close on timeout',async t=>{
  const project=await mkdtemp(join(tmpdir(),'kvasir-ro-reset-'));
  t.after(async()=>{await rm(project,{recursive:true,force:true});});
  await mkdir(join(project,'src'),{recursive:true});
  await writeFile(join(project,'src','app.py'),'V = 1\n');
  execFileSync('git',['init','-q'],{cwd:project});
  execFileSync('git',['config','user.email','test@example.com'],{cwd:project});
  execFileSync('git',['config','user.name','Test'],{cwd:project});
  execFileSync('git',['add','.'],{cwd:project});
  execFileSync('git',['commit','-q','-m','init'],{cwd:project});
  const headSha=execFileSync('git',['rev-parse','HEAD'],{cwd:project,encoding:'utf8'}).trim();

  // Pre-existing 0o555 nested directories in targetDir must be cleaned without EACCES.
  const dst=join(project,'Kvasir-agent','clean-work');
  const roNested=join(dst,'ro_parent','ro_child');
  await mkdir(roNested,{recursive:true});
  await writeFile(join(roNested,'stale.txt'),'old');
  await chmod(roNested,0o555);
  await chmod(join(dst,'ro_parent'),0o555);
  const staged=await stageCleanResetWorkspace(project,dst);
  assert.equal(staged.method,'git_archive');
  assert.equal(await readFile(join(dst,'src','app.py'),'utf8'),'V = 1\n');

  // sanitizeExtractedTree handles 0o555 dirs containing excluded files and excluded 0o555 subdirs.
  const extractTree=join(project,'Kvasir-agent','extract-ro');
  await mkdir(join(extractTree,'ro_box','.claude','nested'),{recursive:true});
  await writeFile(join(extractTree,'ro_box','results.tsv'),'noise');
  await writeFile(join(extractTree,'ro_box','.claude','nested','mem.md'),'secret');
  await writeFile(join(extractTree,'ro_box','keep.py'),'OK = 1\n');
  await chmod(join(extractTree,'ro_box','.claude','nested'),0o555);
  await chmod(join(extractTree,'ro_box','.claude'),0o555);
  await chmod(join(extractTree,'ro_box'),0o555);
  await sanitizeExtractedTree(extractTree);
  assert.equal(await readFile(join(extractTree,'ro_box','keep.py'),'utf8'),'OK = 1\n');
  assert.equal(await access(join(extractTree,'ro_box','results.tsv')).then(()=>true,()=>false),false);
  assert.equal(await access(join(extractTree,'ro_box','.claude')).then(()=>true,()=>false),false);

  // gitArchiveToDir timeout escalates SIGTERM -> SIGKILL and waits for child exit before resolving false.
  const fakeBin=await mkdtemp(join(tmpdir(),'kvasir-fake-tar-'));
  const tarPidFile=join(fakeBin,'tar.pid');
  t.after(async()=>{await rm(fakeBin,{recursive:true,force:true});});
  const fakeTar=join(fakeBin,'tar');
  await writeFile(
    fakeTar,
    `#!/usr/bin/env bash\ntrap '' TERM\necho $$ > ${JSON.stringify(tarPidFile)}\nsleep 15\n`,
  );
  await chmod(fakeTar,0o755);
  const prevPath=process.env.PATH || '';
  process.env.PATH=`${fakeBin}:${prevPath}`;
  try {
    const timedOutDir=join(project,'Kvasir-agent','timed-out-archive');
    const ok=await gitArchiveToDir(project,headSha,timedOutDir,100,150);
    assert.equal(ok,false);
    const tarPid=Number((await readFile(tarPidFile,'utf8')).trim());
    assert.ok(Number.isInteger(tarPid) && tarPid>0);
    let alive=true;
    try { process.kill(tarPid,0); } catch (err) {
      if ((err as NodeJS.ErrnoException).code==='ESRCH') alive=false;
    }
    assert.equal(alive,false,'tar process must be dead before gitArchiveToDir resolves false');
  } finally {
    process.env.PATH=prevPath;
  }
});

test('decision validates replayed runs and exhausted budget before mutating state/ledger, and finish sets phase=ready + editorialGaps',async t=>{
  const {project,cycle,ctx,backend}=await setup(t,async role=>reply(role==='critic'?'Advisory':'Completed round.'));
  await cycle.start(ctx,'No pre-mutation on rejected decisions',{rounds:3,minutes:10,launches:2});
  await cycle.decision('execute','Round 1 work',ctx,undefined,{direction:'d1',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);
  const ledgerBefore=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');

  // Replayed incumbent rejection must not mutate prev.outcome, diagnosticLeads, or ledger.md.
  const replayDir=join(project,'Kvasir-agent','runs','r_rep_check');
  await mkdir(replayDir,{recursive:true});
  await writeFile(join(replayDir,'run.json'),JSON.stringify({
    run_id:'r_rep_check',status:'completed',spec:{result_origin:{kind:'replayed',source_run_id:'r_src'}},
  }));
  await assert.rejects(
    cycle.decision('execute','Try replayed promotion',ctx,undefined,{
      prevOutcome:'established',
      incumbent:{summary:'Replayed bogus',runId:'r_rep_check'},
      diagnosticLead:{summary:'Should not persist'},
    }),
    /cannot promote incumbent directly/,
  );
  assert.equal(cycle.store!.state.ledger![0].outcome,'completed');
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.deepEqual(cycle.store!.state.diagnosticLeads,[]);
  assert.equal(await readFile(join(cycle.store!.directory,'ledger.md'),'utf8'),ledgerBefore);

  // Exhausted budget rejection must not mutate prev.outcome, incumbent, diagnosticLeads, or ledger.md.
  const savedDeadline=cycle.store!.state.deadline;
  cycle.store!.state.deadline=Date.now()-1;
  await assert.rejects(
    cycle.decision('execute','Try over-budget execute',ctx,undefined,{
      prevOutcome:'established',
      incumbent:{summary:'Over-budget incumbent',metric:'0.99'},
      diagnosticLead:{summary:'Over-budget diag'},
    }),
    /Research budget exhausted/,
  );
  assert.equal(cycle.store!.state.status,'limited');
  assert.equal(cycle.store!.state.ledger![0].outcome,'completed');
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.deepEqual(cycle.store!.state.diagnosticLeads,[]);
  assert.equal(await readFile(join(cycle.store!.directory,'ledger.md'),'utf8'),ledgerBefore);

  // Finish with incumbent.runId (even when store.state.requests is empty) sets phase="ready" and avoids false no_managed_run_receipts_attached gap.
  cycle.store!.state.status='active';
  cycle.store!.state.deadline=savedDeadline;
  backend.runs.set('r_ext_finish',{run_id:'r_ext_finish',status:'completed',metric:0.95});
  const fin=await cycle.decision('finish','Finished with verified external run.',ctx,undefined,{
    incumbent:{summary:'External confirmed winner',runId:'r_ext_finish',metric:'0.95'},
  });
  assert.equal(fin.status,'completed');
  assert.equal(cycle.store!.state.phase,'ready');
  const claimMap=JSON.parse(await readFile(fin.claim_map_path!,'utf8'));
  assert.deepEqual(claimMap.editorial_gaps,[]);
  assert.ok(claimMap.embedded_run_receipts.some((r:any)=>r.run_id==='r_ext_finish'));
  const finalClaim=claimMap.claims.find((c:any)=>c.claim_id==='FINAL');
  assert.deepEqual(finalClaim.run_ids,['r_ext_finish']);
});

test('loadSelectedEvidence skips .pdf, rejects NUL binary files, and enforces 256 KiB read cap',async t=>{
  const {project,cycle,ctx}=await setup(t,async role=>{
    if (role==='critic') {
      return {
        text:[
          'Advisory critique.',
          '',
          '## Selected Evidence',
          '- `papers/Report.PDF` — raw pdf must be skipped',
          '- `weights.bin` — binary NUL must be skipped',
          '- `big.log:1-2` — head within 256 KiB cap',
          '- `big.log:20000-20002` — tail beyond 256 KiB cap',
          '- `notes.txt:1-1` — safe utf-8 text',
        ].join('\n'),
        evidence:'FALLBACK_EVIDENCE_TEXT',
        usage:{input:2,output:2},
      };
    }
    return reply('Done.');
  });
  await mkdir(join(project,'papers'),{recursive:true});
  await writeFile(join(project,'papers','Report.PDF'),'%PDF-1.4\nRAW_PDF_SECRET\n');
  await writeFile(join(project,'weights.bin'),Buffer.from('HDR\x00BINARY_NUL_SECRET'));
  const filler='x'.repeat(63)+'\n';
  await writeFile(join(project,'big.log'),`BIG_HEAD_ONE\nBIG_HEAD_TWO\n${filler.repeat(5000)}BIG_TAIL_SECRET\n`);
  await writeFile(join(project,'notes.txt'),'SAFE_UTF8_LINE\n');

  await cycle.start(ctx,'Guard selected evidence reads',{rounds:2,minutes:5,launches:1});
  const obs=await readFile(join(cycle.store!.directory,cycle.store!.state.observation!),'utf8');
  assert.ok(obs.includes('BIG_HEAD_ONE') && obs.includes('BIG_HEAD_TWO'));
  assert.ok(obs.includes('SAFE_UTF8_LINE'));
  assert.ok(!obs.includes('RAW_PDF_SECRET'));
  assert.ok(!obs.includes('BINARY_NUL_SECRET'));
  assert.ok(!obs.includes('BIG_TAIL_SECRET'));
  assert.ok(!obs.includes('FALLBACK_EVIDENCE_TEXT'));
});

test('finish separates non-completed denominator runs into attempt_receipts, reports unmatched requests in editorial_gaps, and verifies claim-map.json',async t=>{
  let roundExec=0;
  const fixture=await setup(t,async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory');
    roundExec++;
    if(roundExec===1){
      const keyFail=`${fixture.cycle.store!.state.id}-r0001-fail`;
      await options.tracker!.before({project:fixture.project,idempotency_key:keyFail});
      fixture.backend.runs.set('r_fail_1',{run_id:'r_fail_1',status:'failed',evidence_status:'invalid',exit_code:1});
      await options.tracker!.after({project:fixture.project,idempotency_key:keyFail},{ok:true,run_id:'r_fail_1'});
      const keyOk=`${fixture.cycle.store!.state.id}-r0001-ok`;
      await options.tracker!.before({project:fixture.project,idempotency_key:keyOk});
      fixture.backend.runs.set('r_ok_1',{run_id:'r_ok_1',status:'completed',evidence_status:'recorded',exit_code:0});
      await options.tracker!.after({project:fixture.project,idempotency_key:keyOk},{ok:true,run_id:'r_ok_1'});
      const keyUnmatched=`${fixture.cycle.store!.state.id}-r0001-unmatched`;
      await options.tracker!.before({project:fixture.project,idempotency_key:keyUnmatched});
      return reply('Round 1 had a failed attempt, a completed run, and an unmatched launch request.');
    }
    return reply('Done.');
  });

  await fixture.cycle.start(fixture.ctx,'Separate denominator attempts and verify claim-map',{rounds:3,minutes:10,launches:5});
  await fixture.cycle.decision('execute','Run experiment with retry',fixture.ctx,undefined,{direction:'d1',intent:'explore_new'});
  await fixture.cycle.boundary(boundary(),fixture.ctx);

  const fin=await fixture.cycle.decision('finish','Completed with supporting run and failed denominator attempt.',fixture.ctx,undefined,{
    incumbent:{summary:'Confirmed run',runId:'r_ok_1',metric:'0.88'},
  });
  assert.equal(fin.status,'completed');
  assert.deepEqual(fin.claim_map_verification,{checked:false,ok:false,issues:[],reason:'kvasir_not_initialized'});
  const claimMap=JSON.parse(await readFile(fin.claim_map_path!,'utf8'));
  assert.deepEqual(claimMap.embedded_run_receipts.map((r:any)=>r.run_id),['r_ok_1']);
  assert.deepEqual(claimMap.attempt_receipts.map((r:any)=>r.run_id),['r_fail_1']);
  const byId=new Map<string,any>(claimMap.claims.map((c:any)=>[c.claim_id,c]));
  assert.deepEqual(byId.get('R1').run_ids,['r_ok_1']);
  assert.deepEqual(byId.get('R1').attempt_run_ids,['r_fail_1']);
  assert.deepEqual(byId.get('FINAL').run_ids,['r_ok_1']);
  assert.ok(claimMap.editorial_gaps.some((g:string)=>g.startsWith('unmatched_request_key:')));
  assert.ok(!claimMap.editorial_gaps.includes('no_managed_run_receipts_attached'));

  // Real initialized Kvasir project verifies claim-map.json end-to-end via EvidenceService.verify_claim_map_file.
  const realProj=await mkdtemp(join(tmpdir(),'kvasir-claim-verify-'));
  let realCycle:ResearchCycle|undefined;
  t.after(async()=>{await realCycle?.shutdown();await rm(realProj,{recursive:true,force:true});});
  const py=process.env.KVASIR_PYTHON || 'python3';
  const repoRoot=join(import.meta.dirname,'..');
  execFileSync(py,[join(repoRoot,'scripts','ka_admin.py'),'init','--project',realProj],{cwd:repoRoot});
  await writeFile(join(realProj,'data.txt'),'x\n');
  await writeFile(
    join(realProj,'eval.py'),
    'import json, os, pathlib, sys\n' +
    'if sys.argv[1] == "fail": raise SystemExit(1)\n' +
    'out = pathlib.Path(os.environ["KVASIR_RUN_DIR"]) / "metrics.json"\n' +
    'out.write_text(json.dumps({"score": 0.91}), encoding="utf-8")\n',
  );
  await writeFile(join(realProj,'env.json'),JSON.stringify({
    schema_version:1,env_id:'env_v',baseline:{repo_path:'.'},
    protected_files:[{path:'eval.py'}],datasets:[{path:'data.txt'}],
    primary_metric:{name:'score',direction:'maximize',parser:'json_path',path:'score'},
  }));
  await writeFile(join(realProj,'spec_fail.json'),JSON.stringify({
    schema_version:1,purpose:'baseline',command:[py,'eval.py','fail'],cwd:'.',
    environment_path:'env.json',method_id:'base',seed:1,
    resources:{timeout_seconds:30,max_log_bytes:65536},metrics_path:'metrics.json',outputs:['metrics.json'],
  }));
  await writeFile(join(realProj,'spec_ok.json'),JSON.stringify({
    schema_version:1,purpose:'baseline',command:[py,'eval.py','ok'],cwd:'.',
    environment_path:'env.json',method_id:'base',seed:2,
    resources:{timeout_seconds:30,max_log_bytes:65536},metrics_path:'metrics.json',outputs:['metrics.json'],
  }));
  const runSpec=(specPath:string,key:string)=>JSON.parse(execFileSync(py,[
    '-c',
    [
      'import json, sys, time',
      'sys.path.insert(0, sys.argv[1])',
      'from kvasir_agent.services.evidence import EvidenceService, TERMINAL',
      'svc = EvidenceService(sys.argv[2])',
      'r = svc.run(sys.argv[3], sys.argv[4])',
      'while r["status"] not in TERMINAL:',
      '    time.sleep(0.05)',
      '    r = svc.status(r["run_id"])',
      'print(json.dumps(r))',
    ].join('\n'),
    repoRoot,realProj,specPath,key,
  ],{cwd:repoRoot,encoding:'utf8'}));

  let activeTools=['read','bash','ka_experiment'];
  const realPi={getAllTools:()=>[{name:'read'}],getActiveTools:()=>activeTools,setActiveTools:(tools:string[])=>{activeTools=[...tools];},sendMessage:()=>{}} as unknown as ExtensionAPI;
  const realCtx={cwd:realProj,sessionManager:{getSessionFile:()=>'/session/real.jsonl'}} as unknown as ExtensionCommandContext;
  const realBackend=new Backend(py);
  realCycle=new ResearchCycle(realPi,realBackend,async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory');
    const cid=realCycle!.store!.state.id;
    const failKey=`${cid}-r0001-fail`;
    await options.tracker!.before({project:realProj,idempotency_key:failKey});
    const rFail=runSpec('spec_fail.json',failKey);
    await options.tracker!.after({project:realProj,idempotency_key:failKey},rFail);
    const okKey=`${cid}-r0001-ok`;
    await options.tracker!.before({project:realProj,idempotency_key:okKey});
    const rOk=runSpec('spec_ok.json',okKey);
    await options.tracker!.after({project:realProj,idempotency_key:okKey},rOk);
    return reply('Executed failed attempt then valid baseline.');
  });

  await realCycle.start(realCtx,'Verify real claim-map with failed + completed run',{rounds:3,minutes:10,launches:4});
  await realCycle.decision('execute','Run both attempts',realCtx,undefined,{direction:'base',intent:'explore_new'});
  await realCycle.boundary(boundary(),realCtx);
  const okRunId=realCycle.store!.state.requests.find(r=>r.key.endsWith('-ok'))!.runId!;
  const realFin=await realCycle.decision('finish','Verified real run despite earlier failed attempt.',realCtx,undefined,{
    incumbent:{summary:'Valid baseline',runId:okRunId,metric:'0.91'},
  });
  assert.equal(realFin.status,'completed');
  assert.deepEqual(realFin.claim_map_verification,{checked:true,ok:true,issues:[]});
  const realClaimMap=JSON.parse(await readFile(realFin.claim_map_path!,'utf8'));
  assert.equal(realClaimMap.embedded_run_receipts.length,1);
  assert.equal(realClaimMap.attempt_receipts.length,1);
  assert.equal(realClaimMap.embedded_run_receipts[0].run_id,okRunId);

  // Promoting a failed run as incumbent.runId must stay in R1/FINAL run_ids, flag incumbent_run_not_completed, and fail verifyClaimMap().
  const failRunId=realCycle.store!.state.requests.find(r=>r.key.endsWith('-fail'))!.runId!;
  realCycle.store!.state.status='active';
  realCycle.store!.state.phase='deciding';
  const badFin=await realCycle.decision('finish','Attempted bogus promotion of failed run.',realCtx,undefined,{
    incumbent:{summary:'Bogus failed winner',runId:failRunId,metric:'0.99'},
  });
  assert.equal(badFin.claim_map_verification?.checked,true);
  assert.equal(badFin.claim_map_verification?.ok,false);
  assert.ok((badFin.claim_map_verification?.issues || []).some((issue:string)=>issue.includes(failRunId)));
  const badClaimMap=JSON.parse(await readFile(badFin.claim_map_path!,'utf8'));
  const badById=new Map<string,any>(badClaimMap.claims.map((c:any)=>[c.claim_id,c]));
  assert.ok(badById.get('R1').run_ids.includes(failRunId));
  assert.ok(badById.get('FINAL').run_ids.includes(failRunId));
  assert.ok(badClaimMap.editorial_gaps.includes(`incumbent_run_not_completed:${failRunId}`));
});

test('resume on expired or mid-receipt-expiring deadline never locks tools and terminal stop restores tools',async t=>{
  const lockExists=(dir:string)=>access(join(dir,'writer.lock')).then(()=>true,()=>false);
  const {project,ctx,cycle,backend,active}=await setup(t,async()=>reply('Advisory'));
  const expiredStore=await CycleStore.create(project,'Already expired',{rounds:3,minutes:5,launches:1},['read','bash','ka_experiment']);
  expiredStore.state.status='paused';
  expiredStore.state.deadline=Date.now()-1_000;
  await expiredStore.save();
  await expiredStore.release();

  const resExpired=await cycle.resume(ctx,expiredStore.state.id);
  assert.equal(resExpired.status,'limited');
  assert.deepEqual(active(),['read','bash','ka_experiment']);
  assert.equal(await lockExists(expiredStore.directory),false);

  const origCall=backend.call.bind(backend);
  backend.call=async(name:string,args:Payload)=>{
    if(name==='ka_research_status' && args.run_id){
      await new Promise(resolve=>setTimeout(resolve,80));
    }
    return origCall(name,args);
  };
  const racingStore=await CycleStore.create(project,'Expires during receipts',{rounds:3,minutes:5,launches:1},['read','bash','ka_experiment']);
  const runKey=`${racingStore.state.id}-r1`;
  racingStore.state.status='paused';
  racingStore.state.requests=[{key:runKey,runId:'run_race_1'}];
  racingStore.state.deadline=Date.now()+20;
  await racingStore.save();
  await racingStore.release();
  backend.runs.set('run_race_1',{run_id:'run_race_1',status:'running'});

  const resRacing=await cycle.resume(ctx,racingStore.state.id);
  assert.equal(resRacing.status,'limited');
  assert.deepEqual(active(),['read','bash','ka_experiment']);
  assert.equal(await lockExists(racingStore.directory),false);

  (cycle as any).pi.setActiveTools(['ka_research_step','read']);
  assert.deepEqual(active(),['ka_research_step','read']);
  const stopped=await cycle.stop();
  assert.equal(stopped.status,'limited');
  assert.deepEqual(active(),['read','bash','ka_experiment']);
  assert.equal(await lockExists(racingStore.directory),false);
});

test('decision blocks promoting narrowed_diagnostic or secondary_only prior rounds even when scopeStatus is omitted or reset to original',async t=>{
  const {cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory':'Completed round.'));
  await cycle.start(ctx,'Enforce prior round scope on incumbent promotion',{rounds:5,minutes:10,launches:2});

  await cycle.decision('execute','Run diagnostic subset check',ctx,undefined,{
    direction:'d1',intent:'discriminate',scopeStatus:'narrowed_diagnostic',
  });
  await cycle.boundary(boundary(),ctx);

  await assert.rejects(
    cycle.decision('finish','Try promoting diagnostic round on finish',ctx,undefined,{
      incumbent:{summary:'Diagnostic mirage',metric:'0.99'},
    }),
    /narrowed_diagnostic/,
  );
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.equal(cycle.store!.state.ledger![0].incumbent,undefined);

  await assert.rejects(
    cycle.decision('execute','Try promoting diagnostic round while setting next scope original',ctx,undefined,{
      direction:'d1',intent:'explore_new',scopeStatus:'original',
      incumbent:{summary:'Diagnostic mirage 2',metric:'0.99'},
    }),
    /narrowed_diagnostic/,
  );
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.equal(cycle.store!.state.ledger![0].incumbent,undefined);
  assert.equal(cycle.store!.state.round,1);

  await cycle.decision('execute','Run secondary metric round',ctx,undefined,{
    direction:'d1',intent:'discriminate',scopeStatus:'secondary_only',
  });
  await cycle.boundary(boundary(),ctx);

  await assert.rejects(
    cycle.decision('finish','Try promoting secondary_only round on finish',ctx,undefined,{
      incumbent:{summary:'Secondary mirage',metric:'0.98'},
    }),
    /secondary_only/,
  );
  assert.equal(cycle.store!.state.incumbent,undefined);
  assert.equal(cycle.store!.state.ledger![1].incumbent,undefined);

  await cycle.decision('execute','Run full original target benchmark',ctx,undefined,{
    direction:'d1',intent:'verify_robustness',scopeStatus:'original',
  });
  await cycle.boundary(boundary(),ctx);

  const fin=await cycle.decision('finish','Verified on original target.',ctx,undefined,{
    incumbent:{summary:'Verified original winner',metric:'0.93'},
  });
  assert.equal(fin.status,'completed');
  const finalState=cycle.store!.state;
  assert.equal(finalState.incumbent?.round,3);
  assert.equal(finalState.ledger![2].incumbent,true);
});

test('writer.lock is released after pause, finish, limit, interrupt, and stop, allowing another cycle host to resume safely',async t=>{
  const lockExists=(dir:string)=>access(join(dir,'writer.lock')).then(()=>true,()=>false);
  const project=await mkdtemp(join(tmpdir(),'kvasir-lock-lifecycle-'));
  t.after(async()=>{await rm(project,{recursive:true,force:true});});

  const makeHost=(worker:Worker)=>{
    let activeTools=['read','bash','ka_experiment'];
    const pi={
      getAllTools:()=>[{name:'read'}],
      getActiveTools:()=>activeTools,
      setActiveTools:(tools:string[])=>{activeTools=[...tools];},
      sendMessage:()=>{},
    } as unknown as ExtensionAPI;
    const ctx={
      cwd:project,
      abort:()=>{},
      sessionManager:{getSessionFile:()=>'/session/host.jsonl'},
    } as unknown as ExtensionCommandContext;
    const backend=new RecordedBackend();
    const cycle=new ResearchCycle(pi,backend,worker);
    t.after(async()=>{await cycle.shutdown();});
    return {cycle,ctx,backend,active:()=>activeTools};
  };

  let startedExec!:()=>void, releaseExec!:()=>void;
  const execBegun=new Promise<void>(resolve=>{startedExec=resolve;});
  const execPending=new Promise<void>(resolve=>{releaseExec=resolve;});

  const host1=makeHost(async()=>reply('Host 1 reply'));
  const host2=makeHost(async role=>{
    if(role==='executor'){ startedExec(); await execPending; }
    return reply('Host 2 reply');
  });

  await host1.cycle.start(host1.ctx,'Cross-session handoff',{rounds:4,minutes:10,launches:2});
  const cid=host1.cycle.store!.state.id;
  const dir=host1.cycle.store!.directory;
  assert.equal(await lockExists(dir),true);

  await host1.cycle.pause();
  assert.equal(host1.cycle.status().status,'paused');
  assert.equal(await lockExists(dir),false);

  await host2.cycle.resume(host2.ctx,cid);
  assert.equal(host2.cycle.status().status,'active');
  assert.equal(await lockExists(dir),true);

  await assert.rejects(host1.cycle.stop(),/already owned/);
  assert.equal(await lockExists(dir),true);

  await host1.cycle.shutdown();
  assert.equal(await lockExists(dir),true);
  assert.equal(JSON.parse(await readFile(join(dir,'state.json'),'utf8')).status,'active');

  const inv=host2.cycle.decision('execute','Long round',host2.ctx);
  await execBegun;
  await host2.cycle.pause();
  assert.equal(host2.cycle.active,true);
  assert.equal(await lockExists(dir),true);
  releaseExec();
  await inv;
  await host2.cycle.boundary(boundary(),host2.ctx);
  assert.equal(host2.cycle.status().status,'paused');
  assert.equal(await lockExists(dir),false);

  const stoppedPaused=await host2.cycle.stop();
  assert.equal(stoppedPaused.status,'stopped');
  assert.equal(await lockExists(dir),false);
  assert.equal(JSON.parse(await readFile(join(dir,'state.json'),'utf8')).status,'stopped');

  const host3=makeHost(async()=>reply('Host 3 reply'));
  await host3.cycle.start(host3.ctx,'Terminal transitions release lock',{rounds:2,minutes:10,launches:1});
  const dir3=host3.cycle.store!.directory;
  await host3.cycle.decision('finish','Completed cleanly.',host3.ctx);
  assert.equal(await lockExists(dir3),false);

  await host3.cycle.start(host3.ctx,'Budget limit releases lock',{rounds:1,minutes:10,launches:1});
  const dir4=host3.cycle.store!.directory;
  host3.cycle.store!.state.deadline=Date.now()-1;
  await assert.rejects(host3.cycle.decision('execute','Over budget',host3.ctx),/Research budget exhausted/);
  assert.equal(host3.cycle.status().status,'limited');
  assert.equal(await lockExists(dir4),false);

  await host3.cycle.start(host3.ctx,'Provider error interrupt releases lock',{rounds:2,minutes:10,launches:1});
  const dir5=host3.cycle.store!.directory;
  await host3.cycle.boundary({message:{role:'assistant',content:[],stopReason:'error',errorMessage:'Boom'},messageEntryId:'e1'} as unknown as TurnEndEvent,host3.ctx);
  assert.equal(host3.cycle.status().status,'interrupted');
  assert.equal(await lockExists(dir5),false);

  await host3.cycle.start(host3.ctx,'No-tool-call pause releases lock',{rounds:2,minutes:10,launches:1});
  const dir6=host3.cycle.store!.directory;
  await host3.cycle.boundary({message:{role:'assistant',content:[{type:'text',text:'No decision'}],stopReason:'stop'},messageEntryId:'e2'} as unknown as TurnEndEvent,host3.ctx);
  assert.equal(host3.cycle.status().status,'paused');
  assert.equal(await lockExists(dir6),false);

  let stopStarted!:()=>void;
  const stopBegun=new Promise<void>(resolve=>{stopStarted=resolve;});
  const host4=makeHost(async(role,_prompt,options)=>{
    if(role==='critic') return reply('Advisory');
    stopStarted();
    await new Promise<void>((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('Aborted')),{once:true}));
    return reply('Unreachable');
  });
  await host4.cycle.start(host4.ctx,'Stop mid-execution releases after investigation settles',{rounds:2,minutes:10,launches:1});
  const dir7=host4.cycle.store!.directory;
  const activeInv=host4.cycle.decision('execute','Running work',host4.ctx);
  await stopBegun;
  await host4.cycle.stop();
  await activeInv;
  assert.equal(host4.cycle.status().status,'stopped');
  assert.equal(await lockExists(dir7),false);
});

test('Backend decodes multi-byte UTF-8 stdout and stderr cleanly across split chunks without U+FFFD corruption',async t=>{
  const dir=await mkdtemp(join(tmpdir(),'kvasir-backend-utf8-'));
  t.after(async()=>{await rm(dir,{recursive:true,force:true});});
  const fakePy=join(dir,'fake_backend.py');
  await writeFile(
    fakePy,
    [
      '#!/usr/bin/env python3',
      'import json, sys, time',
      'req = json.loads(sys.stdin.read())',
      'if req.get("mode") == "stderr":',
      '    msg = ("错误诊断🧪" * 300).encode("utf-8")',
      '    sys.stderr.buffer.write(msg[:1])',
      '    sys.stderr.buffer.flush()',
      '    time.sleep(0.02)',
      '    sys.stderr.buffer.write(msg[1:])',
      '    sys.stderr.buffer.flush()',
      '    sys.exit(1)',
      'text = ("中文测试数据🔬" * 5000)',
      'raw = json.dumps({"ok": True, "text": text}, ensure_ascii=False).encode("utf-8")',
      'cut = raw.index("中".encode("utf-8")) + 1',
      'cut2 = raw.index("🔬".encode("utf-8")) + 2',
      'for part in (raw[:cut], raw[cut:cut2], raw[cut2:]):',
      '    sys.stdout.buffer.write(part)',
      '    sys.stdout.buffer.flush()',
      '    time.sleep(0.02)',
    ].join('\n') + '\n',
  );
  await chmod(fakePy,0o755);

  const backend=new Backend(fakePy);
  const expected='中文测试数据🔬'.repeat(5000);
  const res=await backend.request({mode:'stdout'});
  assert.equal(res.ok,true);
  assert.equal(res.text,expected);
  assert.equal(res.text.includes('\uFFFD'),false);

  await assert.rejects(
    backend.request({mode:'stderr'}),
    (err:unknown)=>{
      assert.ok(err instanceof Error);
      assert.ok(err.message.includes('错误诊断🧪'));
      assert.equal(err.message.includes('\uFFFD'),false);
      return true;
    },
  );
});

test('extension schema and decision() unconditionally validate and trim gitRef on incumbent, screeningLead, and diagnosticLead',async t=>{
  const tools=new Map<string,any>();
  const schemaPi={
    registerTool:(def:any)=>{tools.set(def.name,def);},
    registerCommand:()=>{},
    on:()=>()=>{},
    getAllTools:()=>[{name:'read'}],
    getActiveTools:()=>['read'],
    setActiveTools:()=>{},
    sendMessage:()=>{},
  } as unknown as ExtensionAPI;
  const schemaCycle=registerKvasir(schemaPi);
  t.after(async()=>{await schemaCycle.shutdown();});
  const stepProps=tools.get('ka_research_step').parameters.properties;
  const expectedPattern='^[A-Za-z0-9._/~^][A-Za-z0-9._/~^-]{0,63}$';
  for (const field of ['incumbent','screening_lead','diagnostic_lead']) {
    assert.equal(stepProps[field].properties.git_ref.pattern,expectedPattern);
  }

  const {project,cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory':'Completed round.'));
  await mkdir(join(project,'src'),{recursive:true});
  await writeFile(join(project,'src/model.py'),'VAL = 1\n');
  execFileSync('git',['init','-q'],{cwd:project});
  execFileSync('git',['config','user.email','test@example.com'],{cwd:project});
  execFileSync('git',['config','user.name','Test'],{cwd:project});
  execFileSync('git',['add','src/model.py'],{cwd:project});
  execFileSync('git',['commit','-q','-m','baseline'],{cwd:project});
  await cycle.start(ctx,'Validate gitRef unconditionally',{rounds:4,minutes:10,launches:2});
  await cycle.decision('execute','Round 1 work',ctx,undefined,{direction:'d1',intent:'explore_new'});
  await cycle.boundary(boundary(),ctx);
  const ledgerBefore=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');

  for (const badOpts of [
    {prevOutcome:'established',incumbent:{summary:'Bad inc',gitRef:'--exec=bad'},diagnosticLead:{summary:'Should not persist'}},
    {prevOutcome:'established',incumbent:{summary:'Blank inc',gitRef:'   '}},
    {prevOutcome:'established',screeningLead:{summary:'Bad screen',gitRef:'--bad'}},
    {prevOutcome:'established',diagnosticLead:{summary:'Bad diag',gitRef:'bad ref with space'}},
    {prevOutcome:'established',diagnosticLead:{summary:'Overlong diag',gitRef:'a'.repeat(65)}},
  ]) {
    await assert.rejects(
      cycle.decision('execute','Non-clean-reset execute',ctx,undefined,badOpts),
      /Invalid (?:incumbent|screeningLead|diagnosticLead) gitRef/,
    );
    await assert.rejects(
      cycle.decision('finish','Finish with invalid ref',ctx,undefined,badOpts),
      /Invalid (?:incumbent|screeningLead|diagnosticLead) gitRef/,
    );
    assert.equal(cycle.store!.state.round,1);
    assert.equal(cycle.store!.state.ledger![0].outcome,'completed');
    assert.equal(cycle.store!.state.incumbent,undefined);
    assert.equal(cycle.store!.state.screeningLead,undefined);
    assert.deepEqual(cycle.store!.state.diagnosticLeads,[]);
    assert.equal(await readFile(join(cycle.store!.directory,'ledger.md'),'utf8'),ledgerBefore);
  }

  await cycle.decision('execute','Promote trimmed ref without cleanReset',ctx,undefined,{
    direction:'d1',
    intent:'refine_incumbent',
    incumbent:{summary:'Trimmed incumbent',gitRef:'  HEAD  '},
    diagnosticLead:{summary:'Trimmed diag',gitRef:'  HEAD  '},
  });
  assert.equal(cycle.store!.state.incumbent?.gitRef,'HEAD');
  assert.equal(cycle.store!.state.diagnosticLeads?.[0]?.gitRef,'HEAD');
  await cycle.boundary(boundary(),ctx);

  const resetRes=await cycle.decision('execute','Subsequent clean_reset succeeds',ctx,undefined,{
    direction:'d1',
    intent:'explore_new',
    cleanReset:true,
    screeningLead:{summary:'Trimmed screen',gitRef:'  HEAD  '},
  });
  assert.equal(resetRes.ok,true);
  assert.equal(cycle.store!.state.screeningLead?.gitRef,'HEAD');
});

test('uncontracted exploratory mode allows multiple pivots/supplements, renders full diagnostic lead provenance, and writes real claim-map locations',async t=>{
  const {project,cycle,ctx}=await setup(t,async role=>reply(role==='critic'?'Advisory':'Completed round.'));
  await cycle.start(ctx,'Exploratory open search',{rounds:5,minutes:10,launches:4});

  await assert.rejects(
    cycle.decision('execute','Try narrowed incumbent without contract',ctx,undefined,{
      direction:'d1',scopeStatus:'narrowed_diagnostic',incumbent:{summary:'Subset win'},
    }),
    /narrowed_diagnostic/,
  );

  // Multiple supplements on same direction + multiple pivots succeed without a frozen contract.
  await cycle.decision('execute','Supplement 1 on d1',ctx,undefined,{
    direction:'d1',decision:'supplement',
    diagnosticLead:{summary:'Subset gain +1.4',scope:'subset-a',candidatePath:'src/m.py',gitRef:'HEAD'},
  });
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Supplement 2 on d1',ctx,undefined,{direction:'d1',decision:'supplement'});
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Pivot 1 to d2',ctx,undefined,{direction:'d2',decision:'pivot'});
  await cycle.boundary(boundary(),ctx);
  await cycle.decision('execute','Pivot 2 to d3',ctx,undefined,{direction:'d3',decision:'pivot'});
  await cycle.boundary(boundary(),ctx);

  assert.equal(cycle.store!.state.pivotsUsed,2);
  assert.deepEqual(cycle.store!.state.supplementsByDirection,{d1:2});
  const ledgerText=await readFile(join(cycle.store!.directory,'ledger.md'),'utf8');
  assert.ok(ledgerText.includes('pivots=2/unlimited'));
  assert.ok(ledgerText.includes('d1=2/unlimited'));
  assert.ok(ledgerText.includes('scope=subset-a') && ledgerText.includes('git=HEAD') && ledgerText.includes('path=src/m.py'));

  const fin=await cycle.decision('finish','Exploratory search finished cleanly.',ctx);
  const claimMap=JSON.parse(await readFile(fin.claim_map_path!,'utf8'));
  for (const claim of claimMap.claims) {
    assert.ok(!claim.location.includes('ledger.md#round-'),claim.location);
    assert.ok(!claim.location.includes('#summary'),claim.location);
    await access(join(project,claim.location));
  }
  const finalClaim=claimMap.claims.find((c:any)=>c.claim_id==='FINAL');
  assert.equal(finalClaim.location,claimMap.report_path);
});
