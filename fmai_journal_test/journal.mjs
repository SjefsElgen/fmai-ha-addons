// TEST CANDIDATE. Not imported by the Worker or installed in Zigbee2MQTT.
// This journal has NO source ACK, deletion, expiry, or production uploader API.
import {DatabaseSync} from 'node:sqlite';
import {createHash,randomUUID} from 'node:crypto';
import {mkdirSync,existsSync,statSync,statfsSync,openSync,fsyncSync,closeSync} from 'node:fs';
import {resolve,join} from 'node:path';

const APP_ID=0x464d4149;
const hash=value=>createHash('sha256').update(value).digest('hex');
const fail=code=>{throw Object.assign(new Error(code),{code})};
const safeId=value=>typeof value==='string'&&/^[A-Za-z0-9._:-]{1,120}$/.test(value);
const syncDirectory=directory=>{const fd=openSync(directory,'r');try{fsyncSync(fd)}finally{closeSync(fd)}};
const getOriginal=(db,sql,...args)=>{const q=db.prepare(sql);q.setReadBigInts(true);return q.get(...args)};

function original(input){
 if(!input||!safeId(input.publicationId))fail('JOURNAL_PUBLICATION_ID');
 if(typeof input.topic!=='string'||!input.topic||/[\x00+#]/.test(input.topic)||Buffer.byteLength(input.topic)>65535)fail('JOURNAL_TOPIC');
 if(!Buffer.isBuffer(input.payload)&&!(input.payload instanceof Uint8Array))fail('JOURNAL_PAYLOAD_BYTES');
 const payload=Buffer.from(input.payload);
 if(payload.length>262144)fail('JOURNAL_PAYLOAD_BOUND');
 if(![0,1,2].includes(input.qos)||typeof input.retain!=='boolean')fail('JOURNAL_FLAGS');
 if(typeof input.receivedAt!=='string'||!Number.isFinite(Date.parse(input.receivedAt)))fail('JOURNAL_RECEPTION_TIME');
 if(input.sourceAt!=null&&(typeof input.sourceAt!=='string'||!Number.isFinite(Date.parse(input.sourceAt))))fail('JOURNAL_SOURCE_TIME');
 const metadata={schema:1,producer_id:input.producerId,epoch:input.epoch,publication_id:input.publicationId,topic:input.topic,qos:input.qos,retain:input.retain,producer_received_at:input.receivedAt,source_at:input.sourceAt??null};
 const canonical=JSON.stringify({...metadata,payload_base64:payload.toString('base64')});
 return {metadata,payload,canonical,sha256:hash(canonical),bytes:Buffer.byteLength(canonical)};
}

export class ProducerJournal {
 #db;#epoch;#producer;#fault;#disk;#maxBytes;#reserve;
 constructor({directory,producerId,maxBytes=8*1024*1024,reserveBytes=512*1024*1024,fault=()=>{},disk=statfsSync}){
  if(!safeId(producerId)||typeof directory!=='string')fail('JOURNAL_CONFIGURATION');
  if(!Number.isSafeInteger(maxBytes)||maxBytes<1024||!Number.isSafeInteger(reserveBytes)||reserveBytes<0)fail('JOURNAL_LIMITS');
  this.directory=resolve(directory);mkdirSync(this.directory,{recursive:true,mode:0o700});
  this.file=join(this.directory,'mqtt-originals.sqlite');
  this.#producer=producerId;this.#fault=fault;this.#disk=disk;this.#maxBytes=maxBytes;this.#reserve=reserveBytes;
  const empty=!existsSync(this.file)||statSync(this.file).size===0;
  this.#db=new DatabaseSync(this.file);this.#db.exec('PRAGMA busy_timeout=1000');
  try{
   this.#db.exec('BEGIN IMMEDIATE');
   const app=this.#db.prepare('PRAGMA application_id').get().application_id;
   if(app!==APP_ID&&!(app===0&&empty))fail('JOURNAL_NOT_OWNED');
   if(app!==APP_ID){
    this.#db.exec(`CREATE TABLE journal_meta(id INTEGER PRIMARY KEY CHECK(id=1),schema_version INTEGER NOT NULL,producer TEXT NOT NULL,epoch TEXT NOT NULL,used_bytes INTEGER NOT NULL CHECK(used_bytes>=0));
     CREATE TABLE originals(seq INTEGER PRIMARY KEY AUTOINCREMENT,publication_id TEXT NOT NULL UNIQUE,metadata TEXT NOT NULL,payload BLOB NOT NULL,sha256 TEXT NOT NULL,record_bytes INTEGER NOT NULL);
     PRAGMA application_id=${APP_ID}`);
    this.#db.prepare('INSERT INTO journal_meta VALUES(1,1,?,?,0)').run(producerId,randomUUID());
   }
   const meta=this.#db.prepare('SELECT * FROM journal_meta WHERE id=1').get();
   if(meta?.schema_version!==1||meta.producer!==producerId||!safeId(meta.epoch))fail('JOURNAL_IDENTITY_CHANGED');
   this.#epoch=meta.epoch;
   this.#db.exec('COMMIT');
   const mode=this.#db.prepare('PRAGMA journal_mode=WAL').get().journal_mode;
   this.#db.exec('PRAGMA synchronous=FULL');
   if(mode!=='wal'||this.#db.prepare('PRAGMA synchronous').get().synchronous!==2)fail('JOURNAL_DURABILITY_MODE');
   if(this.#db.prepare('PRAGMA quick_check').get().quick_check!=='ok')fail('JOURNAL_DATABASE_INTEGRITY');
   syncDirectory(this.directory);
  }catch(error){try{this.#db.exec('ROLLBACK')}catch{}this.#db.close();throw error}
 }
 #record(row){
  if(!row)return null;
  let m;try{m=JSON.parse(row.metadata)}catch{fail('JOURNAL_METADATA_INTEGRITY')}
  const p=original({publicationId:m.publication_id,topic:m.topic,payload:Buffer.from(row.payload),qos:m.qos,retain:m.retain,receivedAt:m.producer_received_at,sourceAt:m.source_at,producerId:m.producer_id,epoch:m.epoch});
  if(m.producer_id!==this.#producer||m.epoch!==this.#epoch||p.sha256!==row.sha256||p.bytes!==Number(row.record_bytes)||m.publication_id!==row.publication_id)fail('JOURNAL_ORIGINAL_INTEGRITY');
  return {id:this.#epoch+':'+String(row.seq),sequence:String(row.seq),producer_id:this.#producer,epoch:this.#epoch,metadata:m,payload:Buffer.from(row.payload),sha256:row.sha256};
 }
 append(input){
  const p=original({...input,producerId:this.#producer,epoch:this.#epoch});
  this.#db.exec('BEGIN IMMEDIATE');
  try{
   const previous=getOriginal(this.#db,'SELECT * FROM originals WHERE publication_id=?',input.publicationId);
   if(previous){const record=this.#record(previous);if(record.sha256!==p.sha256)fail('JOURNAL_ID_CONFLICT');this.#db.exec('COMMIT');return record}
   const meta=this.#db.prepare('SELECT used_bytes FROM journal_meta WHERE id=1').get();
   if(!Number.isSafeInteger(meta?.used_bytes)||meta.used_bytes<0||!Number.isSafeInteger(meta.used_bytes+p.bytes)||meta.used_bytes+p.bytes>this.#maxBytes)fail('JOURNAL_QUOTA');
   const disk=this.#disk(this.directory,{bigint:true});
   if(BigInt(disk.bavail)*BigInt(disk.bsize)<BigInt(this.#reserve)+BigInt(p.bytes))fail('JOURNAL_DISK_RESERVE');
   const insert=this.#db.prepare('INSERT INTO originals(publication_id,metadata,payload,sha256,record_bytes) VALUES(?,?,?,?,?)');insert.setReadBigInts(true);
   const inserted=insert.run(input.publicationId,JSON.stringify(p.metadata),p.payload,p.sha256,p.bytes);
   this.#db.prepare('UPDATE journal_meta SET used_bytes=used_bytes+? WHERE id=1').run(p.bytes);
   this.#fault('before_commit');
   this.#db.exec('COMMIT');
   this.#fault('after_commit');
   return this.#record(getOriginal(this.#db,'SELECT * FROM originals WHERE seq=?',inserted.lastInsertRowid));
  }catch(error){try{this.#db.exec('ROLLBACK')}catch{}throw error}
 }
 page({after='0',limit=64}={}){
  if(typeof after!=='string'||!/^(0|[1-9][0-9]*)$/.test(after)||BigInt(after)>9223372036854775807n||!Number.isSafeInteger(limit)||limit<1||limit>64)fail('JOURNAL_PAGE_BOUND');
  const query=this.#db.prepare('SELECT * FROM originals WHERE seq>? ORDER BY seq LIMIT ?');query.setReadBigInts(true);
  return query.all(BigInt(after),limit).map(row=>this.#record({...row,record_bytes:Number(row.record_bytes)}));
 }
 status(){const meta=this.#db.prepare('SELECT * FROM journal_meta WHERE id=1').get(),count=this.#db.prepare('SELECT COUNT(*) AS n FROM originals').get().n;return {schema:1,producer_id:this.#producer,epoch:this.#epoch,originals:count,logical_bytes:meta.used_bytes,max_bytes:this.#maxBytes,ack_authority:false,automatic_deletion:false,mode:'verification_only'}}
 close(){this.#db.close()}
}

// The caller MUST await this operation before calling the actual MQTT transport.
// A transport success is never treated as an R2 receipt or original-source ACK.
export async function publishAfterJournal(journal,frame,publish){
 const record=journal.append(frame);
 const m=record.metadata,copy={publicationId:m.publication_id,topic:m.topic,payload:Buffer.from(record.payload),qos:m.qos,retain:m.retain,receivedAt:m.producer_received_at,sourceAt:m.source_at};
 await publish(copy,record);
 return {record,transport_attempted:true,r2_verified:false,source_ack:false};
}
