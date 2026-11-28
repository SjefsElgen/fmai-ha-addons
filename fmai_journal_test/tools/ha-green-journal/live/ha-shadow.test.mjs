import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
import {generateKeyPairSync,createHash,createPublicKey,verify} from 'node:crypto';
import {canonical} from '../../../sensor-producer-protocol.js';
import {DurableProducerSpool} from './spool.mjs';

const stamp='2026-11-28T12:00:00.000Z';
const input=(event_type='state_changed',data={entity_id:'binary_sensor.contact',new_state:{state:'on'}})=>Buffer.from(JSON.stringify({
 id:1,type:'event',event:{event_type,data,time_fired:stamp,context:{id:'ctx-example'}}
}));
test('HA shadow preserves exact identities and bytes through capacity failure, restart and retry',()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-ha-shadow-'));
 const serverPublicKey=generateKeyPairSync('ed25519').publicKey.export({format:'jwk'});
 let fault='',free=1e9;
 const config={directory,serverPublicKey,reserveBytes:0,maxBytes:4096,disk:()=>({bsize:1,bavail:free}),fault:p=>{if(p===fault)throw Error('cut')}};
 let spool=new DurableProducerSpool(config);
 try{
  const raw=input(),one=spool.appendHaShadow(raw,stamp);
  assert.equal(one.payload.source_at,stamp);
  assert.equal(one.payload.context_id,'ctx-example');
  assert.deepEqual(Buffer.from(one.payload.input_base64,'base64'),raw);
  assert.equal(one.payload.input_sha256,createHash('sha256').update(raw).digest('hex'));
  assert.equal(verify(null,Buffer.from(canonical(one.payload)),createPublicKey({key:spool.identity().public_key,format:'jwk'}),Buffer.from(one.signature,'base64')),true);
  assert.equal(spool.batch(),null,'MQTT never receives a shadow record');
  fault='before_ha_shadow_commit';assert.throws(()=>spool.appendHaShadow(input(),stamp),/cut/);assert.equal(spool.readHaShadow().length,1);
  fault='after_ha_shadow_commit';assert.throws(()=>spool.appendHaShadow(input('hue_event',{device_id:'hue-test',type:'short_release'}),stamp),/cut/);
  spool.close();spool=new DurableProducerSpool(config);fault='';
  const records=spool.readHaShadow({after:'1',limit:1});
  assert.equal(records[0].payload.sequence,'2');
  assert.equal(records[0].payload.event_type,'hue_event');
  assert.deepEqual(spool.readHaShadow({after:'1',limit:1}),records);
  const secondSubscription=Buffer.from(raw.toString().replace('"id":1','"id":7'));
  const second=spool.appendHaShadow(secondSubscription,stamp).payload;
  assert.equal(second.sequence,'3','individual occurrences are retained');
  assert.equal(second.event_sha256,one.payload.event_sha256,'subscription identifiers do not affect comparison');
  assert.notEqual(second.input_sha256,one.payload.input_sha256);
  assert.notEqual(records[0].payload.event_sha256,one.payload.event_sha256);
  free=0;assert.throws(()=>spool.appendHaShadow(raw,stamp),/JOURNAL_DISK_RESERVE/);
  assert.equal(spool.haShadowDiskStatus().pressure,'critical');
  free=1e9;assert.throws(()=>spool.appendHaShadow(input('state_changed',{entity_id:'sensor.a',new_state:{state:'z'.repeat(4000)}}),stamp),/JOURNAL_QUOTA/);
  assert.equal(spool.readHaShadow().length,3);
  assert.equal(spool.batch(),null);
 }finally{spool.close();rmSync(directory,{recursive:true,force:true})}
});

test('HA shadow recovers the exact committed record after process termination',()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-ha-shadow-kill-'));
 const serverPublicKey=generateKeyPairSync('ed25519').publicKey.export({format:'jwk'});
 const config={directory,serverPublicKey,reserveBytes:0};
 const moduleUrl=new URL('./spool.mjs',import.meta.url).href;
 const run=(stage)=>spawnSync(process.execPath,['--input-type=module','-e',`
  import {DurableProducerSpool} from ${JSON.stringify(moduleUrl)};
  const spool=new DurableProducerSpool({...JSON.parse(process.argv[1]),fault:point=>{
   if(point===process.argv[2])process.kill(process.pid,'SIGKILL');
  }});
  spool.appendHaShadow(Buffer.from(process.argv[3],'base64'),process.argv[4]);
 `,JSON.stringify(config),stage,input().toString('base64'),stamp],{timeout:5000});
 try{
  assert.equal(run('before_ha_shadow_commit').signal,'SIGKILL');
  assert.equal(run('after_ha_shadow_commit').signal,'SIGKILL');
  const reopened=new DurableProducerSpool(config);
  try{
   const records=reopened.readHaShadow();
   assert.equal(records.length,1);
   assert.equal(records[0].payload.sequence,'1');
   assert.deepEqual(Buffer.from(records[0].payload.input_base64,'base64'),input());
   assert.equal(reopened.batch(),null);
  }finally{reopened.close()}
 }finally{rmSync(directory,{recursive:true,force:true})}
});

test('HA batch stays frozen across retries and only the exact signed projection receipt releases it',async()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-ha-shadow-ack-'));
 const server=generateKeyPairSync('ed25519');
 const config={directory,serverPublicKey:server.publicKey.export({format:'jwk'}),reserveBytes:0};
 const {verifyHaShadowBatch,haShadowReceipt,signProtocol}=await import('../../../sensor-producer-protocol.js');
 const sign=payload=>signProtocol(payload,server.privateKey.export({format:'jwk'}));
 let fault='';
 let spool=new DurableProducerSpool({...config,fault:p=>{if(p===fault)throw Error('power cut')}});
 try{
  assert.equal(spool.freezeHaShadow(),null);
  spool.appendHaShadow(input(),stamp);
  spool.appendHaShadow(input(),stamp);
  const frozen=spool.freezeHaShadow();
  const batch=await verifyHaShadowBatch(frozen.body,spool.identity());
  assert.deepEqual([batch.first,batch.last,batch.sha256],['1','2',frozen.sha256]);
  const other=JSON.parse(frozen.body);
  other.frames[1]=other.frames[0];
  await assert.rejects(verifyHaShadowBatch(canonical(other),spool.identity()),/JOURNAL_HA_SEQUENCE/);
  spool.appendHaShadow(input(),stamp);
  assert.deepEqual(spool.freezeHaShadow(),frozen);
  const receipt=haShadowReceipt(batch);
  const archiveOnly=await sign({...receipt,kind:'archive-ack'});
  assert.throws(()=>spool.acknowledgeHaShadow(archiveOnly),/JOURNAL_ACK_SCOPE/);
  const wrongDigest=await sign({...receipt,sha256:'0'.repeat(64)});
  assert.throws(()=>spool.acknowledgeHaShadow(wrongDigest),/JOURNAL_ACK_SCOPE/);
  const accepted=await sign(receipt);
  fault='before_ha_shadow_ack_commit';
  assert.throws(()=>spool.acknowledgeHaShadow(accepted),/power cut/);
  assert.equal(spool.readHaShadow().length,3);
  fault='after_ha_shadow_ack_commit';
  assert.throws(()=>spool.acknowledgeHaShadow(accepted),/power cut/);
  spool.close();
  spool=new DurableProducerSpool(config);
  assert.deepEqual(spool.acknowledgeHaShadow(accepted),{duplicate:true,acked:'2'});
  assert.equal(spool.readHaShadow().length,1);
  const next=await verifyHaShadowBatch(spool.freezeHaShadow().body,spool.identity());
  assert.deepEqual([next.value.batch,next.first,next.last],['2','3','3']);
  assert.equal(spool.batch(),null);
 }finally{spool.close();rmSync(directory,{recursive:true,force:true})}
});

test('large HA frames split at the wire bound without skipping a sequence',async()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-ha-shadow-bound-'));
 const server=generateKeyPairSync('ed25519');
 const config={directory,serverPublicKey:server.publicKey.export({format:'jwk'}),reserveBytes:0};
 const {verifyHaShadowBatch,haShadowReceipt,signProtocol,PRODUCER_MAX_BATCH}=await import('../../../sensor-producer-protocol.js');
 const spool=new DurableProducerSpool(config);
 try{
  const raw=input('state_changed',{entity_id:'sensor.test',new_state:{state:'x'.repeat(1800000)}});
  for(let i=0;i<4;i++)spool.appendHaShadow(raw,stamp);
  const frozen=spool.freezeHaShadow();
  assert.ok(Buffer.byteLength(frozen.body)<=PRODUCER_MAX_BATCH);
  const batch=await verifyHaShadowBatch(frozen.body,spool.identity());
  assert.deepEqual([batch.first,batch.last],['1','3']);
  const receipt=await signProtocol(haShadowReceipt(batch),server.privateKey.export({format:'jwk'}));
  assert.equal(spool.acknowledgeHaShadow(receipt).released,3);
  const next=await verifyHaShadowBatch(spool.freezeHaShadow().body,spool.identity());
  assert.deepEqual([next.first,next.last],['4','4']);
 }finally{spool.close();rmSync(directory,{recursive:true,force:true})}
});

test('SQLite reuses released HA journal pages on the next batch',async()=>{
 const directory=mkdtempSync(join(tmpdir(),'fmai-ha-shadow-reuse-'));
 const {DatabaseSync}=await import('node:sqlite');
 const {verifyHaShadowBatch,haShadowReceipt,signProtocol}=await import('../../../sensor-producer-protocol.js');
 const server=generateKeyPairSync('ed25519');
 const spool=new DurableProducerSpool({directory,serverPublicKey:server.publicKey.export({format:'jwk'}),reserveBytes:0});
 const db=new DatabaseSync(spool.file);
 try{
  const raw=input('state_changed',{entity_id:'sensor.synthetic',new_state:{state:'x'.repeat(120000)}});
  const record=()=>{for(let i=0;i<8;i++)spool.appendHaShadow(raw,stamp);return spool.freezeHaShadow()};
  const ack=async frozen=>{
   const verified=await verifyHaShadowBatch(frozen.body,spool.identity());
   return signProtocol(haShadowReceipt(verified),server.privateKey.export({format:'jwk'}));
  };
  const first=record(),pages=db.prepare('PRAGMA page_count').get().page_count;
  const receipt=await ack(first);
  assert.equal(spool.acknowledgeHaShadow(receipt).released,8);
  assert.equal(spool.haShadowDiskStatus().ha_logical_bytes,0);
  assert.ok(db.prepare('PRAGMA freelist_count').get().freelist_count>0);
  const next=record();
  assert.ok(db.prepare('PRAGMA page_count').get().page_count<=pages+3);
  assert.equal(spool.readHaShadow().length,8);
  assert.equal(spool.acknowledgeHaShadow(await ack(next)).released,8);
  assert.equal(spool.readHaShadow().length,0);
  assert.equal(db.prepare('PRAGMA wal_checkpoint(TRUNCATE)').get().busy,0);
 }finally{db.close();spool.close();rmSync(directory,{recursive:true,force:true})}
});
