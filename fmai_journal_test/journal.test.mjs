import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,existsSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {spawnSync} from 'node:child_process';
import {DatabaseSync} from 'node:sqlite';
import {ProducerJournal,publishAfterJournal} from './journal.mjs';

const frame=(publicationId='one',payload=Buffer.from('{"temperature":0,"humidity":43.123456789}'))=>({publicationId,topic:'fmai-verification/synthetic',payload,qos:0,retain:false,receivedAt:'2026-11-02T16:00:00.123456+01:00',sourceAt:null});
const fixture=options=>{const directory=mkdtempSync(join(tmpdir(),'fmai-journal-test-')),config={directory,producerId:'synthetic-producer',reserveBytes:0,...options},journal=new ProducerJournal(config);return{directory,config,journal,cleanup(){try{journal.close()}catch{}rmSync(directory,{recursive:true,force:true})}}};

test('exact binary bytes, zero/high precision, actual reception time and source identity survive reopening',()=>{
 const x=fixture();try{const input=frame('binary',Buffer.from([0,255,10,13,195,165])),r=x.journal.append(input);x.journal.append(frame());x.journal.close();const reopened=new ProducerJournal(x.config);
 try{const page=reopened.page();assert.equal(page[0].id,r.id);assert.deepEqual(page[0].payload,input.payload);assert.equal(page[0].metadata.producer_received_at,input.receivedAt);assert.equal(page[0].metadata.source_at,null);assert.deepEqual(page[1].payload,frame().payload);assert.equal(reopened.status().originals,2);assert.equal(reopened.status().ack_authority,false);assert.equal(reopened.status().automatic_deletion,false)}finally{reopened.close()}
 }finally{x.cleanup()}
});
test('equal new reports are distinct; retry identity is idempotent and conflicting identity never overwrites',()=>{
 const x=fixture();try{const a=x.journal.append(frame('a')),again=x.journal.append(frame('a')),b=x.journal.append(frame('b'));assert.equal(a.id,again.id);assert.notEqual(a.id,b.id);assert.deepEqual(a.payload,b.payload);assert.throws(()=>x.journal.append(frame('a',Buffer.from('changed'))),{code:'JOURNAL_ID_CONFLICT'});assert.equal(x.journal.status().originals,2);assert.deepEqual(x.journal.page()[0].payload,frame().payload)}finally{x.cleanup()}
});
test('transport is called only after a different SQLite connection can read the committed original',async()=>{
 const x=fixture();try{let sent=0;const result=await publishAfterJournal(x.journal,frame(),async(packet,record)=>{const reader=new ProducerJournal(x.config);try{const saved=reader.page()[0];assert.equal(saved.id,record.id);assert.deepEqual(saved.payload,packet.payload);assert.equal(saved.sha256,record.sha256);sent++}finally{reader.close()}});assert.equal(sent,1);assert.equal(result.source_ack,false);assert.equal(result.r2_verified,false);assert.equal(typeof x.journal.acknowledge,'undefined')}finally{x.cleanup()}
});
test('disk headroom and journal quota reject before publication without deleting an older original',async()=>{
 for(const mode of ['disk','quota']){let low=false;const x=fixture({maxBytes:1024,reserveBytes:512,disk:()=>({bavail:low?0n:1000000n,bsize:4096n})});try{const saved=x.journal.append(frame('a'));low=mode==='disk';let sent=0;const big=frame('b',Buffer.alloc(1000));await assert.rejects(()=>publishAfterJournal(x.journal,mode==='disk'?frame('b'):big,async()=>sent++),{code:mode==='disk'?'JOURNAL_DISK_RESERVE':'JOURNAL_QUOTA'});assert.equal(sent,0);assert.equal(x.journal.status().originals,1);assert.equal(x.journal.page()[0].id,saved.id)}finally{x.cleanup()}}
});
test('failure before commit rolls back; unknown return after commit retains the original without publishing',async()=>{
 for(const point of ['before_commit','after_commit']){const x=fixture({fault:stage=>{if(stage===point)throw Error('injected storage failure')}});try{let sent=0;await assert.rejects(()=>publishAfterJournal(x.journal,frame(),async()=>sent++),/injected storage failure/);assert.equal(sent,0);assert.equal(x.journal.status().originals,point==='after_commit'?1:0);x.journal.close();const reader=new ProducerJournal({...x.config,fault:undefined});try{assert.equal(reader.page().length,point==='after_commit'?1:0);if(point==='after_commit')assert.deepEqual(reader.page()[0].payload,frame().payload)}finally{reader.close()}}finally{x.cleanup()}}
});
test('real process SIGKILL before/after COMMIT preserves earlier rows and never reaches transport',()=>{
 for(const point of ['before_commit','after_commit']){const x=fixture();try{x.journal.append(frame('earlier'));x.journal.close();const sentFile=join(x.directory,'transport-called');
 const script=`import{ProducerJournal,publishAfterJournal}from ${JSON.stringify(new URL('./journal.mjs',import.meta.url).href)};import{writeFileSync}from'node:fs';const j=new ProducerJournal({...JSON.parse(process.env.TEST_CONFIG),fault:p=>{if(p===process.env.TEST_POINT)process.kill(process.pid,'SIGKILL')}});await publishAfterJournal(j,{...JSON.parse(process.env.TEST_FRAME),payload:Buffer.from(JSON.parse(process.env.TEST_FRAME).payload)},async()=>writeFileSync(process.env.TEST_SENT,'sent'));`;
 const input=frame('crashed'),childEnv={...process.env};delete childEnv.NODE_TEST_CONTEXT;const child=spawnSync(process.execPath,['--input-type=module','-e',script],{env:{...childEnv,TEST_CONFIG:JSON.stringify(x.config),TEST_POINT:point,TEST_FRAME:JSON.stringify({...input,payload:[...input.payload]}),TEST_SENT:sentFile},encoding:'utf8'});assert.equal(child.signal,'SIGKILL',child.stderr);assert.equal(existsSync(sentFile),false);
 const reader=new ProducerJournal(x.config);try{const rows=reader.page();assert.equal(rows.length,point==='after_commit'?2:1);assert.equal(rows[0].metadata.publication_id,'earlier');if(point==='after_commit'){const retry=reader.append(input);assert.equal(retry.id,rows[1].id);assert.equal(reader.status().originals,2)}}finally{reader.close()}
 }finally{x.cleanup()}}
});
test('transport failure and duplicate replay retain the same original; replay cannot acknowledge or discard it',async()=>{
 const x=fixture();try{await assert.rejects(()=>publishAfterJournal(x.journal,frame(),async()=>{throw Error('network down')}),/network down/);const id=x.journal.page()[0].id;let sent=0;for(let i=0;i<2;i++){const result=await publishAfterJournal(x.journal,frame(),async()=>sent++);assert.equal(result.record.id,id);assert.equal(result.source_ack,false)}assert.equal(sent,2);assert.equal(x.journal.status().originals,1)}finally{x.cleanup()}
});
test('bounded partial pages resume using exact sequence strings including values above 2^53',()=>{
 const x=fixture();try{const db=new DatabaseSync(x.journal.file);db.prepare("INSERT INTO sqlite_sequence(name,seq) VALUES('originals',?)").run(9007199254740993n);db.close();const a=x.journal.append(frame('a')),b=x.journal.append(frame('b'));assert.equal(a.sequence,'9007199254740994');assert.equal(b.sequence,'9007199254740995');assert.equal(x.journal.page({limit:1})[0].id,a.id);assert.equal(x.journal.page({after:a.sequence,limit:1})[0].id,b.id);assert.throws(()=>x.journal.page({limit:65}),{code:'JOURNAL_PAGE_BOUND'})}finally{x.cleanup()}
});
test('producer identity mismatch and changed stored bytes fail closed without rewriting originals',()=>{
 const x=fixture();try{x.journal.append(frame());assert.throws(()=>new ProducerJournal({...x.config,producerId:'another-producer'}),{code:'JOURNAL_IDENTITY_CHANGED'});const db=new DatabaseSync(x.journal.file);db.prepare('UPDATE originals SET payload=? WHERE publication_id=?').run(Buffer.from('corrupt'),'one');db.close();assert.throws(()=>x.journal.page(),{code:'JOURNAL_ORIGINAL_INTEGRITY'});assert.equal(x.journal.status().originals,1)}finally{x.cleanup()}
});
test('an unrelated existing SQLite database is refused without schema modification',()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-unrelated-'));try{const file=join(directory,'mqtt-originals.sqlite'),db=new DatabaseSync(file);db.exec("CREATE TABLE keep(value TEXT);INSERT INTO keep VALUES('original')");db.close();assert.throws(()=>new ProducerJournal({directory,producerId:'synthetic'}),{code:'JOURNAL_NOT_OWNED'});const reader=new DatabaseSync(file);try{assert.equal(reader.prepare('SELECT value FROM keep').get().value,'original');assert.equal(reader.prepare("SELECT COUNT(*) n FROM sqlite_master WHERE type='table'").get().n,1)}finally{reader.close()}}finally{rmSync(directory,{recursive:true,force:true})}
});
