// Shared byte/signature protocol. No network, storage or source ACK capability.
export const PRODUCER_PROTOCOL='fmai-producer-journal-v2';
export const PRODUCER_FIELD='__fmai_journal';
export const PRODUCER_DESTINATION='selftest-only/local/synthetic';
export const PRODUCER_MAX_INPUT=2*1024*1024;
export const PRODUCER_MAX_BATCH=8*1024*1024;
export const PRODUCER_MAX_RECORDS=1024;
const enc=new TextEncoder(),dec=new TextDecoder('utf-8',{fatal:true});
export const protocolError=code=>{throw Object.assign(Error(code),{code})};
export function canonical(value){
 if(value===null||typeof value==='boolean'||typeof value==='string')return JSON.stringify(value);
 if(typeof value==='number'&&Number.isFinite(value))return JSON.stringify(value);
 if(Array.isArray(value))return '['+value.map(canonical).join(',')+']';
 if(value&&typeof value==='object'&&Object.getPrototypeOf(value)===Object.prototype)return '{'+Object.keys(value).sort().map(k=>JSON.stringify(k)+':'+canonical(value[k])).join(',')+'}';
 protocolError('JOURNAL_CANONICAL_VALUE');
}
export const utf8=text=>enc.encode(text);
export const text=bytes=>dec.decode(bytes);
export const sequence=value=>typeof value==='string'&&/^[1-9][0-9]{0,18}$/.test(value)&&BigInt(value)<=9223372036854775807n;
export const publicKeyValid=k=>k?.kty==='OKP'&&k.crv==='Ed25519'&&/^[A-Za-z0-9_-]{43}$/.test(k.x||'')&&!('d'in k);
export function base64(bytes){if(typeof Buffer!=='undefined')return Buffer.from(bytes).toString('base64');let s='';for(let i=0;i<bytes.length;i+=24576)s+=String.fromCharCode(...bytes.subarray(i,i+24576));return btoa(s)}
export function unbase64(s,max=PRODUCER_MAX_BATCH){if(typeof s!=='string'||s.length>Math.ceil(max/3)*4||(s.length%4!==0||!/^[A-Za-z0-9+/]*={0,2}$/.test(s)))protocolError('JOURNAL_BASE64');const b=typeof Buffer!=='undefined'?new Uint8Array(Buffer.from(s,'base64')):Uint8Array.from(atob(s),c=>c.charCodeAt(0));if(b.length>max||base64(b)!==s)protocolError('JOURNAL_BASE64');return b}
export const digest=async bytes=>[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(v=>v.toString(16).padStart(2,'0')).join('');
export const publicationId=m=>'jp:'+m.producer+':'+m.epoch+':'+m.sequence;
export function validatePublication(m){
 const keys=['protocol','producer','epoch','sequence','at','topic','qos','retain','properties','source','basis','input_sha256','input_size','empty'];
 if(!m||Object.keys(m).length!==keys.length||keys.some(k=>!Object.hasOwn(m,k))||m.protocol!==PRODUCER_PROTOCOL||!/^p-[a-f0-9]{24}$/.test(m.producer||'')||!/^[a-f0-9-]{36}$/.test(m.epoch||'')||!sequence(m.sequence)||typeof m.at!=='string'||!Number.isFinite(Date.parse(m.at))||typeof m.topic!=='string'||!m.topic||utf8(m.topic).length>65535||/[\0+#]/.test(m.topic)||![0,1,2].includes(m.qos)||typeof m.retain!=='boolean'||m.properties!==null&&(typeof m.properties!=='object'||utf8(canonical(m.properties)).length>16384)||!['publication','cached_state','retained_republish','bridge'].includes(m.basis)||!m.source||!['device','group','bridge'].includes(m.source.kind)||typeof m.source.id!=='string'||!m.source.id||m.source.id.length>120||m.source.kind==='device'&&!/^[a-f0-9]{16}$/.test(m.source.id)||Object.keys(m.source).sort().join(',')!=='id,kind'||!/^[a-f0-9]{64}$/.test(m.input_sha256||'')||!Number.isSafeInteger(m.input_size)||m.input_size<0||m.input_size>PRODUCER_MAX_INPUT||typeof m.empty!=='boolean')protocolError('JOURNAL_PUBLICATION_SCHEMA');return m;
}
export function wrapPublication(input,m,signature){
 validatePublication(m);const raw=text(input);let parsed;try{parsed=JSON.parse(raw)}catch{protocolError('JOURNAL_ENTITY_JSON')}
 if(!parsed||typeof parsed!=='object'||Array.isArray(parsed)||raw[0]!=='{'||raw.at(-1)!=='}'||Object.hasOwn(parsed,PRODUCER_FIELD)||m.empty!==(Object.keys(parsed).length===0)||input.length!==m.input_size||unbase64(signature,64).length!==64)protocolError('JOURNAL_ENTITY_JSON');
 return utf8('{"'+PRODUCER_FIELD+'":'+canonical({meta:m,signature})+(m.empty?'':',')+raw.slice(1));
}
export function unwrapPublication(payload){
 if(typeof payload!=='string'||utf8(payload).length>PRODUCER_MAX_INPUT+98304||!payload.startsWith('{"'+PRODUCER_FIELD+'":'))protocolError('JOURNAL_WIRE');
 let v;try{v=JSON.parse(payload)}catch{protocolError('JOURNAL_WIRE')}
 const p=v[PRODUCER_FIELD];if(!p||Object.keys(p).sort().join(',')!=='meta,signature')protocolError('JOURNAL_WIRE');validatePublication(p.meta);
 const prefix='{"'+PRODUCER_FIELD+'":'+canonical(p)+(p.meta.empty?'':',');
 if(!payload.startsWith(prefix))protocolError('JOURNAL_WIRE');
 const input=utf8('{'+payload.slice(prefix.length));
 if(input.length!==p.meta.input_size||text(wrapPublication(input,p.meta,p.signature))!==payload)protocolError('JOURNAL_WIRE');
 return {meta:p.meta,signature:p.signature,input,id:publicationId(p.meta)};
}
const publicKeys=new Map();
async function importedPublic(k){if(!publicKeyValid(k))protocolError('JOURNAL_SIGNATURE');if(!publicKeys.has(k.x)){if(publicKeys.size>=8)publicKeys.delete(publicKeys.keys().next().value);publicKeys.set(k.x,crypto.subtle.importKey('jwk',k,{name:'Ed25519'},false,['verify']))}return publicKeys.get(k.x)}
export async function verifyPublication(event,registration){
 const p=unwrapPublication(event?.payload);const m=p.meta;
 if(!registration||registration.producer!==m.producer||registration.epoch!==m.epoch||!publicKeyValid(registration.public_key)||typeof registration.base_topic!=='string'||!m.topic.startsWith(registration.base_topic+'/')||event.topic!==m.topic||await digest(p.input)!==m.input_sha256)protocolError('JOURNAL_PUBLICATION_BINDING');
 const key=await importedPublic(registration.public_key);
 if(!await crypto.subtle.verify('Ed25519',key,unbase64(p.signature,64),utf8(canonical(m))))protocolError('JOURNAL_SIGNATURE');
 return p;
}
export async function signProtocol(payload,privateJwk){const key=await crypto.subtle.importKey('jwk',privateJwk,{name:'Ed25519'},false,['sign']);return {payload,signature:base64(new Uint8Array(await crypto.subtle.sign('Ed25519',key,utf8(canonical(payload)))))}}
export async function verifyProtocol(envelope,publicJwk){if(!publicKeyValid(publicJwk)||!envelope||typeof envelope.signature!=='string')protocolError('JOURNAL_SIGNATURE');const key=await importedPublic(publicJwk);if(!await crypto.subtle.verify('Ed25519',key,unbase64(envelope.signature,64),utf8(canonical(envelope.payload))))protocolError('JOURNAL_SIGNATURE');return envelope.payload}
export function batchKey(producer,epoch,batch){if(!/^p-[a-f0-9]{24}$/.test(producer||'')||!/^[a-f0-9-]{36}$/.test(epoch||'')||!sequence(batch))protocolError('JOURNAL_BATCH_ID');return 'synthetic-journal/v1/producer-journal/v2/'+producer+'/'+epoch+'/'+batch.padStart(20,'0')+'.json.gz'}
export async function verifyJournalFrame(frame,registration){
 if(!frame||Object.keys(frame).sort().join(',')!=='augmented,input_base64,meta,signature,wire_base64'||typeof frame.augmented!=='boolean')protocolError('JOURNAL_FRAME_SCHEMA');
 const m=validatePublication(frame.meta),input=unbase64(frame.input_base64,PRODUCER_MAX_INPUT);
 const checks={producer:m.producer===registration?.producer,epoch:m.epoch===registration?.epoch,public_key:publicKeyValid(registration?.public_key),base_topic:typeof registration?.base_topic==='string',topic_scope:m.topic.startsWith(registration?.base_topic+'/')||(!frame.augmented&&m.source.kind==='bridge'&&m.basis==='bridge'),input_size:input.length===m.input_size,input_sha256:await digest(input)===m.input_sha256};
 if(Object.values(checks).some(v=>!v))throw Object.assign(Error('JOURNAL_FRAME_IDENTITY'),{code:'JOURNAL_FRAME_IDENTITY',diagnostic:{sequence:m.sequence,source_kind:m.source.kind,basis:m.basis,augmented:frame.augmented,checks}});
 await verifyProtocol({payload:m,signature:frame.signature},registration.public_key);
 const wire=frame.augmented?unbase64(frame.wire_base64,PRODUCER_MAX_INPUT+98304):input;
 if(frame.augmented){if(base64(wrapPublication(input,m,frame.signature))!==frame.wire_base64)protocolError('JOURNAL_FRAME_WIRE')}else if(frame.wire_base64!==null)protocolError('JOURNAL_FRAME_WIRE');
 return {meta:m,input,wire,id:publicationId(m),augmented:frame.augmented};
}
export async function verifyJournalBatch(body,registration){
 if(typeof body!=='string'||utf8(body).length>PRODUCER_MAX_BATCH)protocolError('JOURNAL_BATCH_BOUND');let v;try{v=JSON.parse(body)}catch{protocolError('JOURNAL_BATCH_JSON')}
 if(!v||Object.keys(v).sort().join(',')!=='batch,epoch,frames,producer,protocol'||v.protocol!==PRODUCER_PROTOCOL||v.producer!==registration?.producer||v.epoch!==registration?.epoch||!sequence(v.batch)||!Array.isArray(v.frames)||!v.frames.length||v.frames.length>PRODUCER_MAX_RECORDS||canonical(v)!==body)protocolError('JOURNAL_BATCH_SCHEMA');
 const frames=[];for(const frame of v.frames){const f=await verifyJournalFrame(frame,registration);if(frames.length&&BigInt(f.meta.sequence)!==BigInt(frames.at(-1).meta.sequence)+1n)protocolError('JOURNAL_BATCH_SEQUENCE');frames.push(f)}
 return {value:v,frames,sha256:await digest(utf8(body)),key:batchKey(v.producer,v.epoch,v.batch),first:frames[0].meta.sequence,last:frames.at(-1).meta.sequence};
}

export const HA_SHADOW_PROTOCOL='fmai-ha-shadow-v1';
export const HA_SHADOW_MAX_RECORDS=64;

export async function verifyHaShadowBatch(body,registration){
 if(typeof body!=='string'||utf8(body).length>PRODUCER_MAX_BATCH)protocolError('JOURNAL_HA_BATCH_BOUND');
 let v;
 try{v=JSON.parse(body)}catch{protocolError('JOURNAL_HA_BATCH_SCHEMA')}
 if(!v||v.protocol!==HA_SHADOW_PROTOCOL||!/^p-[a-f0-9]{24}$/.test(v.producer||'')||
    !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(v.epoch||'')||
    v.producer!==registration?.producer||v.epoch!==registration?.epoch||
    !sequence(v.batch)||!Array.isArray(v.frames)||v.frames.length<1||v.frames.length>HA_SHADOW_MAX_RECORDS||
    Object.keys(v).length!==5||canonical(v)!==body)protocolError('JOURNAL_HA_BATCH_SCHEMA');
 let first,prior;
 for(const frame of v.frames){
  const p=await verifyProtocol(frame,registration.public_key);
  if(p?.protocol!==HA_SHADOW_PROTOCOL||Object.keys(p).length!==12||p.producer!==v.producer||p.epoch!==v.epoch||!sequence(p.sequence)||
     (prior&&BigInt(p.sequence)!==BigInt(prior)+1n)||typeof p.received_at!=='string'||!Number.isFinite(Date.parse(p.received_at)))protocolError('JOURNAL_HA_SEQUENCE');
  first??=p.sequence;
  prior=p.sequence;
  const bytes=unbase64(p.input_base64,PRODUCER_MAX_INPUT);
  let message;
  try{message=JSON.parse(text(bytes))}catch{protocolError('JOURNAL_HA_EVENT')}
  const event=message?.event;
  const id=event?.event_type==='state_changed'?event.data?.entity_id:event?.event_type==='hue_event'?event.data?.device_id:null;
  if(message?.type!=='event'||typeof id!=='string'||!id||id!==p.source_id||event.event_type!==p.event_type||
     event.time_fired!==p.source_at||typeof p.source_at!=='string'||!Number.isFinite(Date.parse(p.source_at))||(event.context?.id??null)!==p.context_id||
     await digest(bytes)!==p.input_sha256||await digest(utf8(canonical(event)))!==p.event_sha256)protocolError('JOURNAL_HA_EVENT');
 }
 return {value:v,first,last:prior,sha256:await digest(utf8(body))};
}

export function haShadowReceipt(batch){
 const {value:v,first,last,sha256}=batch;
 return {protocol:HA_SHADOW_PROTOCOL,kind:'original-and-projection-ack',destination:PRODUCER_DESTINATION,
  producer:v.producer,epoch:v.epoch,batch:v.batch,first,last,count:v.frames.length,sha256,
  key:'synthetic-journal/v1/ha-edge/'+v.producer+'/'+v.epoch+'/'+v.batch.padStart(20,'0')+'.json.gz'};
}
