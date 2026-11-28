import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {randomUUID} from 'node:crypto';
import {ProducerJournal} from './journal.mjs';
const require=createRequire(import.meta.url);
const fixture=name=>{const api=require('./test-fixtures/publisher-'+name+'.cjs');api.setConfig({mqtt:{base_topic:'fmai-verification',force_disable_retain:false}});api.errors.length=0;const bus=new api.EventBus(),mqtt=new api.Mqtt(bus),sent=[];mqtt.client={connected:true,publishAsync:async(...args)=>sent.push(args)};return {...api,bus,mqtt,sent}};
const storage=()=>{const directory=mkdtempSync(join(tmpdir(),'fmai-publisher-test-')),config={directory,producerId:'synthetic-z2m',reserveBytes:0},journal=new ProducerJournal(config);return{directory,config,journal,close(){journal.close();rmSync(directory,{recursive:true,force:true})}}};

test('unmodified real upstream EventBus logs a journal failure but still publishes: observer is NOT a durability gate',async()=>{
 const x=fixture('original');x.bus.onMQTTMessagePublished({},()=>{throw Error('synthetic disk failure')});await x.mqtt.publish('sensor','{"temperature":0}');assert.equal(x.sent.length,1);assert.ok(x.errors.some(args=>String(args).includes('synthetic disk failure')));
});
test('candidate actual publisher commits exact final topic and bytes before its MQTT client is called',async()=>{
 const x=fixture('gated'),s=storage();try{x.mqtt.fmaiBeforePublish=frame=>s.journal.append({...frame,publicationId:randomUUID()});const original=x.mqtt.client.publishAsync;x.mqtt.client.publishAsync=async(...args)=>{const reader=new ProducerJournal(s.config);try{const saved=reader.page()[0];assert.equal(saved.metadata.topic,args[0]);assert.deepEqual(saved.payload,Buffer.from(args[1]));assert.equal(saved.metadata.qos,args[2].qos)}finally{reader.close()}return original(...args)};
 await x.mqtt.publish('sensor','{"temperature":0,"humidity":43.123456789,"name":"Synthetic sensor"}',{clientOptions:{qos:1,retain:false}});assert.equal(x.sent.length,1);assert.equal(s.journal.status().originals,1);
 }finally{s.close()}
});
test('candidate fails closed on journal write failure or absent receipt and never emits a misleading published event',async()=>{
 for(const gate of [()=>{throw Error('disk unavailable')},()=>undefined]){const x=fixture('gated');let observed=0;x.bus.onMQTTMessagePublished({},()=>observed++);x.mqtt.fmaiBeforePublish=gate;await assert.rejects(()=>x.mqtt.publish('sensor','{"temperature":0}'),/disk unavailable|FMAI_JOURNAL_RECEIPT_UNCONFIRMED/);assert.equal(x.sent.length,0);assert.equal(observed,0)}
});
test('asynchronous observer-style gate is rejected rather than publishing ahead of an unresolved durable write',async()=>{
 const x=fixture('gated');let finish;x.mqtt.fmaiBeforePublish=()=>new Promise(resolve=>{finish=resolve});await assert.rejects(()=>x.mqtt.publish('sensor','payload'),/FMAI_JOURNAL_ASYNC_GATE/);assert.equal(x.sent.length,0);finish(undefined);
});
test('disconnected transport still leaves a durable original for later replay',async()=>{
 const x=fixture('gated'),s=storage();try{x.mqtt.client.disconnected=true;x.mqtt.fmaiBeforePublish=frame=>s.journal.append({...frame,publicationId:randomUUID()});await x.mqtt.publish('sensor','{"temperature":0}');assert.equal(x.sent.length,0);assert.equal(s.journal.status().originals,1);assert.equal(s.journal.status().ack_authority,false)}finally{s.close()}
});
test('effective retain/QoS are pinned before the journal and cannot be changed afterwards by an observer',async()=>{
 const x=fixture('gated'),s=storage();try{x.setConfig({mqtt:{base_topic:'fmai-verification',force_disable_retain:true}});x.mqtt.fmaiBeforePublish=frame=>s.journal.append({...frame,publicationId:randomUUID()});x.bus.onMQTTMessagePublished({},event=>{event.options.clientOptions.retain=true;event.options.clientOptions.qos=2});await x.mqtt.publish('sensor','payload',{clientOptions:{qos:1,retain:true}});const saved=s.journal.page()[0];assert.equal(saved.metadata.retain,false);assert.equal(x.sent[0][2].retain,false);assert.equal(saved.metadata.qos,1);assert.equal(x.sent[0][2].qos,1)}finally{s.close()}
});
