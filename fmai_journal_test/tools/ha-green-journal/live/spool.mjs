// Local delivery copies. Permanent originals exist in verified R2 before release.
import {DatabaseSync} from 'node:sqlite';
import {createHash,generateKeyPairSync,createPrivateKey,sign,verify,createPublicKey,randomUUID} from 'node:crypto';
import {mkdirSync,openSync,fsyncSync,closeSync,statfsSync,existsSync,statSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {HA_SHADOW_PROTOCOL,HA_SHADOW_MAX_RECORDS,haShadowReceipt,PRODUCER_PROTOCOL,PRODUCER_DESTINATION,PRODUCER_MAX_INPUT,PRODUCER_MAX_BATCH,PRODUCER_MAX_RECORDS,canonical,base64,unbase64,utf8,text,validatePublication,wrapPublication,publicationId,protocolError as fail,publicKeyValid} from '../../../sensor-producer-protocol.js';
const HA_SHADOW_BYTE_LIMIT=32*1024*1024;
const APP=0x464d4a32,sha=v=>createHash('sha256').update(v).digest('hex');
const syncDir=p=>{const fd=openSync(p,'r');try{fsyncSync(fd)}finally{closeSync(fd)}};
export class DurableProducerSpool{
 #db;#meta;#private;#server;#max;#reserve;#disk;#fault;
 constructor({directory,serverPublicKey,maxBytes=256*1024*1024,reserveBytes=512*1024*1024,disk=statfsSync,fault=()=>{}}){
  if(!publicKeyValid(serverPublicKey)||!Number.isSafeInteger(maxBytes)||maxBytes<4096||!Number.isSafeInteger(reserveBytes)||reserveBytes<0)fail('JOURNAL_CONFIGURATION');
  this.directory=resolve(directory);mkdirSync(this.directory,{recursive:true,mode:0o700});this.file=join(this.directory,'producer-journal-v2.sqlite');this.#max=maxBytes;this.#reserve=reserveBytes;this.#disk=disk;this.#fault=fault;
  const fresh=!existsSync(this.file)||statSync(this.file).size===0;this.#db=new DatabaseSync(this.file);this.#db.exec('PRAGMA busy_timeout=5000');
  try{this.#db.exec('BEGIN IMMEDIATE');const app=this.#db.prepare('PRAGMA application_id').get().application_id;if(app!==APP&&!(fresh&&app===0))fail('JOURNAL_NOT_OWNED');
   if(app!==APP){const kp=generateKeyPairSync('ed25519'),pub=kp.publicKey.export({format:'jwk'}),producer='p-'+sha(pub.x).slice(0,24),epoch=randomUUID();
    this.#db.exec(`CREATE TABLE meta(id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL);CREATE TABLE copies(seq INTEGER PRIMARY KEY AUTOINCREMENT,frame TEXT NOT NULL,bytes INTEGER NOT NULL);CREATE TABLE frozen(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL,sha TEXT NOT NULL);CREATE TABLE rpc_nonces(nonce TEXT PRIMARY KEY,at INTEGER NOT NULL);PRAGMA application_id=${APP}`);
    this.#db.prepare('INSERT INTO meta VALUES(1,?)').run(JSON.stringify({schema:2,producer,epoch,private_key:kp.privateKey.export({format:'jwk'}),public_key:pub,server_public_key:serverPublicKey,acked:'0',next_batch:'1',used_bytes:0,released_copies:0,last_receipt:null}));
   }
   const m=this.#db.prepare('SELECT value FROM meta WHERE id=1').get();this.#meta=JSON.parse(m.value);if(this.#meta.schema!==2||canonical(this.#meta.server_public_key)!==canonical(serverPublicKey))fail('JOURNAL_IDENTITY_CHANGED');
   this.#private=createPrivateKey({key:this.#meta.private_key,format:'jwk'});this.#server=createPublicKey({key:serverPublicKey,format:'jwk'});this.#db.exec('COMMIT');
   if(this.#db.prepare('PRAGMA journal_mode=WAL').get().journal_mode!=='wal')fail('JOURNAL_DURABILITY');this.#db.exec('PRAGMA synchronous=FULL');if(this.#db.prepare('PRAGMA synchronous').get().synchronous!==2||this.#db.prepare('PRAGMA quick_check').get().quick_check!=='ok')fail('JOURNAL_DURABILITY');syncDir(this.directory);
  }catch(e){try{this.#db.exec('ROLLBACK')}catch{}this.#db.close();throw e}
 }
 #load(){this.#meta=JSON.parse(this.#db.prepare('SELECT value FROM meta WHERE id=1').get().value);return this.#meta}
 #save(m){this.#db.prepare('UPDATE meta SET value=? WHERE id=1').run(JSON.stringify(m))}
 identity(){const m=this.#load();return {protocol:PRODUCER_PROTOCOL,producer:m.producer,epoch:m.epoch,public_key:m.public_key}}
 status(){const m=this.#load();return {...this.identity(),acked:m.acked,next_batch:m.next_batch,pending:this.#db.prepare('SELECT COUNT(*) n FROM copies').get().n,oldest_pending_at:this.#db.prepare("SELECT json_extract(frame,'$.meta.at') at FROM copies ORDER BY seq LIMIT 1").get()?.at||null,logical_bytes:m.used_bytes,max_bytes:this.#max,released_verified_copies:m.released_copies,device_publications:m.device_publications||0,last_device_at:m.last_device_at||null,last_receipt:m.last_receipt}}
 sign(payload){return {payload,signature:sign(null,Buffer.from(canonical(payload)),this.#private).toString('base64')}}
 verifyServer(envelope){if(!envelope||!verify(null,Buffer.from(canonical(envelope.payload)),this.#server,Buffer.from(unbase64(envelope.signature,64))))fail('JOURNAL_SERVER_SIGNATURE');return envelope.payload}
 append({topic,payload,qos=0,retain=false,properties=null,source={kind:'bridge',id:'bridge'},basis='bridge',at=new Date().toISOString(),augment=false}){
  const input=Buffer.from(payload);if(input.length>PRODUCER_MAX_INPUT)fail('JOURNAL_INPUT_BOUND');
  this.#db.exec('BEGIN IMMEDIATE');try{const m=this.#load(),disk=this.#disk(this.directory,{bigint:true});if(BigInt(disk.bavail)*BigInt(disk.bsize)<BigInt(this.#reserve)+BigInt(input.length*12+1048576))fail('JOURNAL_DISK_RESERVE');
   const insert=this.#db.prepare("INSERT INTO copies(frame,bytes) VALUES('',0)");insert.setReadBigInts(true);const seq=String(insert.run().lastInsertRowid);
   let empty=false;if(augment){const parsed=JSON.parse(input.toString('utf8'));empty=Object.keys(parsed).length===0}
   const meta={protocol:PRODUCER_PROTOCOL,producer:m.producer,epoch:m.epoch,sequence:seq,at,topic,qos,retain,properties,source,basis,input_sha256:sha(input),input_size:input.length,empty};validatePublication(meta);
   const sig=sign(null,Buffer.from(canonical(meta)),this.#private).toString('base64');const wire=augment?Buffer.from(wrapPublication(input,meta,sig)):input;
   const frame={meta,signature:sig,input_base64:input.toString('base64'),wire_base64:augment?wire.toString('base64'):null,augmented:augment};const serialized=canonical(frame),bytes=Buffer.byteLength(serialized);
   if(m.used_bytes+bytes>this.#max)fail('JOURNAL_QUOTA');this.#db.prepare('UPDATE copies SET frame=?,bytes=? WHERE seq=?').run(serialized,bytes,BigInt(seq));m.used_bytes+=bytes;if(source.kind==='device'&&basis==='publication'){m.device_publications=(m.device_publications||0)+1;m.last_device_at=at;}this.#save(m);this.#fault('before_commit');this.#db.exec('COMMIT');this.#fault('after_commit');
   const stored=this.#db.prepare('SELECT frame FROM copies WHERE seq=?').get(BigInt(seq));if(stored?.frame!==serialized)fail('JOURNAL_READBACK');
   return {id:publicationId(meta),frame,payload:wire,sha256:sha(serialized)};
  }catch(e){try{this.#db.exec('ROLLBACK')}catch{}throw e}
 }
 // Offline shadow prototype: retain signed HA originals in the same durable
 // store and quota. These are not MQTT frames and cannot use MQTT archive ACK.
 appendHaShadow(raw,receivedAt=new Date().toISOString()){
  const input=Buffer.from(raw);
  if(input.length>PRODUCER_MAX_INPUT||!Number.isFinite(Date.parse(receivedAt)))fail('JOURNAL_HA_SHADOW_BOUND');
  let message;
  try{message=JSON.parse(input.toString('utf8'))}catch{fail('JOURNAL_HA_SHADOW_EVENT')}
  const event=message?.event;
  if(message?.type!=='event'||!['state_changed','hue_event'].includes(event?.event_type)||!Number.isFinite(Date.parse(event.time_fired))||
   (event.event_type==='state_changed'&&typeof event.data?.entity_id!=='string')||
   (event.event_type==='hue_event'&&typeof event.data?.device_id!=='string'))fail('JOURNAL_HA_SHADOW_EVENT');
  this.#db.exec('BEGIN IMMEDIATE');
  try{
   const m=this.#load(),disk=this.#disk(this.directory,{bigint:true});
   if(BigInt(disk.bavail)*BigInt(disk.bsize)<BigInt(this.#reserve)+BigInt(input.length*12+1048576))fail('JOURNAL_DISK_RESERVE');
   this.#db.exec('CREATE TABLE IF NOT EXISTS ha_shadow(seq INTEGER PRIMARY KEY AUTOINCREMENT,frame TEXT NOT NULL)');
   const insert=this.#db.prepare("INSERT INTO ha_shadow(frame) VALUES('')");insert.setReadBigInts(true);
   const sequence=String(insert.run().lastInsertRowid);
   const payload={protocol:HA_SHADOW_PROTOCOL,producer:m.producer,epoch:m.epoch,sequence,
    event_type:event.event_type,source_id:event.event_type==='state_changed'?event.data.entity_id:event.data.device_id,
    context_id:event.context?.id??null,source_at:event.time_fired,received_at:receivedAt,
    // HA assigns subscription IDs per connection. Match the event across two
    // subscriptions for shadow comparison, while retaining each original frame.
    event_sha256:sha(canonical(event)),input_sha256:sha(input),input_base64:input.toString('base64')};
   const frame=this.sign(payload),serialized=canonical(frame),bytes=Buffer.byteLength(serialized);
   if(m.used_bytes+bytes>this.#max||((m.ha_shadow_bytes||0)+bytes)>HA_SHADOW_BYTE_LIMIT)fail('JOURNAL_QUOTA');
   this.#db.prepare('UPDATE ha_shadow SET frame=? WHERE seq=?').run(serialized,BigInt(sequence));
   m.used_bytes+=bytes;m.ha_shadow_bytes=(m.ha_shadow_bytes||0)+bytes;
   this.#save(m);this.#fault('before_ha_shadow_commit');this.#db.exec('COMMIT');this.#fault('after_ha_shadow_commit');
   if(this.#db.prepare('SELECT frame FROM ha_shadow WHERE seq=?').get(BigInt(sequence))?.frame!==serialized)fail('JOURNAL_READBACK');
   return frame;
  }catch(error){try{this.#db.exec('ROLLBACK')}catch{}throw error}
 }
 readHaShadow({after='0',limit=64}={}){
  if(typeof after!=='string'||!/^(0|[1-9][0-9]{0,18})$/.test(after)||BigInt(after)>9223372036854775807n||!Number.isInteger(limit)||limit<1||limit>64)fail('JOURNAL_HA_SHADOW_BOUND');
  if(!this.#db.prepare("SELECT 1 FROM sqlite_master WHERE name='ha_shadow'").get())return [];
  const frames=[];
  let bytes=0;
  const query=this.#db.prepare('SELECT frame FROM ha_shadow WHERE seq>? ORDER BY seq LIMIT ?');
  for(const {frame} of query.iterate(BigInt(after),limit)){
   const length=Buffer.byteLength(frame);
   if(bytes+length>PRODUCER_MAX_BATCH)break;
   frames.push(JSON.parse(frame));
   bytes+=length;
  }
  return frames;
 }
 haShadowDiskStatus(){
  const m=this.#load(),disk=this.#disk(this.directory,{bigint:true});
  const available=Number(BigInt(disk.bavail)*BigInt(disk.bsize));
  const bytes=path=>{try{return statSync(path).size}catch(error){if(error.code==='ENOENT')return 0;throw error}};
  const shadow=m.ha_shadow_bytes||0;
  const pressure=available<=this.#reserve||m.used_bytes>=this.#max||shadow>=HA_SHADOW_BYTE_LIMIT?'critical':
   available<this.#reserve+128*1024*1024||m.used_bytes>=this.#max*0.8||shadow>=HA_SHADOW_BYTE_LIMIT*0.8?'warning':'ok';
  return {pressure,available_bytes:available,reserve_bytes:this.#reserve,
   database_bytes:bytes(this.file),wal_bytes:bytes(this.file+'-wal'),
   mqtt_logical_bytes:m.used_bytes-shadow,ha_logical_bytes:shadow,
   ha_acked:m.ha_shadow_acked||'0'};
 }
 freezeHaShadow(){
  this.#db.exec('BEGIN IMMEDIATE');
  try{
   const m=this.#load();
   const prior=this.#readHaShadowFrozen();
   if(prior){
    if(sha(prior.body)!==prior.sha256)fail('JOURNAL_FROZEN_INTEGRITY');
    this.#db.exec('COMMIT');
    return {...prior};
   }
   const after=m.ha_shadow_acked||'0';
   const batch={protocol:HA_SHADOW_PROTOCOL,producer:m.producer,epoch:m.epoch,batch:m.ha_shadow_next||'1',frames:[]};
   let bytes=Buffer.byteLength(canonical(batch));
   for(const frame of this.readHaShadow({after,limit:HA_SHADOW_MAX_RECORDS})){
    if(BigInt(frame.payload.sequence)!==BigInt(after)+BigInt(batch.frames.length)+1n)fail('JOURNAL_HA_SEQUENCE');
    const added=Buffer.byteLength(canonical(frame))+(batch.frames.length?1:0);
    if(bytes+added>PRODUCER_MAX_BATCH){if(!batch.frames.length)fail('JOURNAL_HA_BATCH_BOUND');break}
    bytes+=added;
    batch.frames.push(frame);
   }
   if(!batch.frames.length){this.#db.exec('COMMIT');return null}
   const body=canonical(batch);
   const frozen={body,sha256:sha(body)};
   this.#db.exec('CREATE TABLE IF NOT EXISTS ha_shadow_frozen(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL,sha256 TEXT NOT NULL)');
   this.#db.prepare('INSERT INTO ha_shadow_frozen VALUES(1,?,?)').run(body,frozen.sha256);
   this.#db.exec('COMMIT');
   return frozen;
  }catch(error){try{this.#db.exec('ROLLBACK')}catch{}throw error}
 }
 acknowledgeHaShadow(envelope){
  const receipt=this.verifyServer(envelope);
  this.#db.exec('BEGIN IMMEDIATE');
  try{
   const m=this.#load();
   if(m.ha_shadow_last_receipt&&canonical(envelope)===canonical(m.ha_shadow_last_receipt)){
    this.#db.exec('COMMIT');
    return {duplicate:true,acked:m.ha_shadow_acked};
   }
   const frozen=this.#readHaShadowFrozen();
   if(!frozen||sha(frozen.body)!==frozen.sha256)fail('JOURNAL_ACK_WITHOUT_BATCH');
   const value=JSON.parse(frozen.body),first=value.frames[0].payload.sequence,last=value.frames.at(-1).payload.sequence;
   const expected=haShadowReceipt({value,first,last,sha256:frozen.sha256});
   if(canonical(receipt)!==canonical(expected)||BigInt(first)!==BigInt(m.ha_shadow_acked||'0')+1n)fail('JOURNAL_ACK_SCOPE');
   const actual=this.readHaShadow({after:m.ha_shadow_acked||'0',limit:value.frames.length});
   if(canonical(actual)!==canonical(value.frames))fail('JOURNAL_HA_SEQUENCE');
   const deleted=this.#db.prepare('DELETE FROM ha_shadow WHERE seq BETWEEN ? AND ?').run(BigInt(first),BigInt(last));
   if(deleted.changes!==value.frames.length)fail('JOURNAL_HA_SEQUENCE');
   const bytes=value.frames.reduce((sum,frame)=>sum+Buffer.byteLength(canonical(frame)),0);
   m.used_bytes-=bytes;
   m.ha_shadow_bytes-=bytes;
   m.ha_shadow_acked=last;
   m.ha_shadow_next=String(BigInt(value.batch)+1n);
   m.ha_shadow_last_receipt=envelope;
   this.#db.exec('DELETE FROM ha_shadow_frozen WHERE id=1');
   this.#save(m);
   this.#fault('before_ha_shadow_ack_commit');
   this.#db.exec('COMMIT');
   this.#fault('after_ha_shadow_ack_commit');
   return {acked:last,released:value.frames.length};
  }catch(error){try{this.#db.exec('ROLLBACK')}catch{}throw error}
 }
 #readHaShadowFrozen(){
  if(!this.#db.prepare("SELECT 1 FROM sqlite_master WHERE name='ha_shadow_frozen'").get())return null;
  return this.#db.prepare('SELECT body,sha256 FROM ha_shadow_frozen WHERE id=1').get()||null;
 }
 batch(){
  this.#db.exec('BEGIN IMMEDIATE');try{const m=this.#load(),old=this.#db.prepare('SELECT * FROM frozen WHERE id=1').get();if(old){if(sha(old.body)!==old.sha)fail('JOURNAL_FROZEN_INTEGRITY');this.#db.exec('COMMIT');return {body:old.body,sha256:old.sha}}
   const query=this.#db.prepare('SELECT seq,frame FROM copies ORDER BY seq LIMIT ?');query.setReadBigInts(true);const rows=query.iterate(PRODUCER_MAX_RECORDS);
   const frames=[];let size=Buffer.byteLength(canonical({protocol:PRODUCER_PROTOCOL,producer:m.producer,epoch:m.epoch,batch:m.next_batch,frames:[]}));
   for(const row of rows){const next=size+Buffer.byteLength(row.frame)+(frames.length?1:0);if(next>PRODUCER_MAX_BATCH){if(!frames.length)fail('JOURNAL_BATCH_BOUND');break}const f=JSON.parse(row.frame);if(f.meta.sequence!==String(row.seq)||BigInt(f.meta.sequence)!==BigInt(m.acked)+BigInt(frames.length)+1n)fail('JOURNAL_SEQUENCE_GAP');frames.push(f);size=next}
   if(!frames.length){this.#db.exec('COMMIT');return null}
   const body=canonical({protocol:PRODUCER_PROTOCOL,producer:m.producer,epoch:m.epoch,batch:m.next_batch,frames}),hash=sha(body);this.#db.prepare('INSERT INTO frozen VALUES(1,?,?)').run(body,hash);this.#db.exec('COMMIT');return {body,sha256:hash};
  }catch(e){try{this.#db.exec('ROLLBACK')}catch{}throw e}
 }
 acknowledge(envelope,{releaseVerifiedCopies=false}={}){
  const p=this.verifyServer(envelope);this.#db.exec('BEGIN IMMEDIATE');try{const m=this.#load();if(canonical(envelope)===canonical(m.last_receipt)){this.#db.exec('COMMIT');return {duplicate:true,acked:m.acked}}
   const batch=this.#db.prepare('SELECT * FROM frozen WHERE id=1').get();if(!batch||sha(batch.body)!==batch.sha)fail('JOURNAL_ACK_WITHOUT_BATCH');const value=JSON.parse(batch.body),first=value.frames[0].meta.sequence,last=value.frames.at(-1).meta.sequence;
   const expected={protocol:PRODUCER_PROTOCOL,kind:'archive-ack',destination:PRODUCER_DESTINATION,producer:m.producer,epoch:m.epoch,first,last,batch:value.batch,count:value.frames.length,sha256:batch.sha,key:'synthetic-journal/v1/producer-journal/v2/'+m.producer+'/'+m.epoch+'/'+value.batch.padStart(20,'0')+'.json.gz'};
   if(canonical(p)!==canonical(expected)||BigInt(first)!==BigInt(m.acked)+1n)fail('JOURNAL_ACK_SCOPE');
   // Only delivery copies covered by the signed full-R2-readback receipt may go.
   // Without release, no cursor advances: staged verification cannot bypass data.
   if(!releaseVerifiedCopies){this.#db.exec('COMMIT');return {verified:true,released:false,acked:m.acked}}
   const bytes=this.#db.prepare('SELECT COALESCE(SUM(bytes),0) n FROM copies WHERE seq<=?').get(BigInt(last)).n;
   this.#db.prepare('DELETE FROM copies WHERE seq<=?').run(BigInt(last));this.#db.exec('DELETE FROM frozen WHERE id=1');m.acked=last;m.next_batch=String(BigInt(value.batch)+1n);m.used_bytes-=bytes;m.released_copies+=value.frames.length;m.last_receipt=envelope;this.#save(m);this.#fault('before_ack_commit');this.#db.exec('COMMIT');this.#fault('after_ack_commit');return {verified:true,released:true,acked:last};
  }catch(e){try{this.#db.exec('ROLLBACK')}catch{}throw e}
 }
 claimNonce(nonce,at){if(typeof nonce!=='string'||!/^[a-f0-9]{48}$/.test(nonce)||!Number.isSafeInteger(at))fail('JOURNAL_RPC_NONCE');this.#db.exec('BEGIN IMMEDIATE');try{if(this.#db.prepare('SELECT 1 FROM rpc_nonces WHERE nonce=?').get(nonce)){this.#db.exec('COMMIT');return false}this.#db.prepare('DELETE FROM rpc_nonces WHERE at<?').run(at-600000);if(this.#db.prepare('SELECT COUNT(*) n FROM rpc_nonces').get().n>=2048)fail('JOURNAL_RPC_NONCE_BOUND');this.#db.prepare('INSERT INTO rpc_nonces VALUES(?,?)').run(nonce,at);this.#db.exec('COMMIT');return true}catch(e){try{this.#db.exec('ROLLBACK')}catch{}throw e}}
 close(){this.#db.close()}
}
