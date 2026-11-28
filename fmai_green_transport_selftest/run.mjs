import {createHash,generateKeyPairSync,randomUUID,sign} from 'node:crypto';
import {existsSync,readFileSync,writeFileSync,renameSync} from 'node:fs';
import {join} from 'node:path';

const hash=value=>createHash('sha256').update(value).digest('hex');
const canonical=value=>{
 if(Array.isArray(value))return '['+value.map(canonical).join(',')+']';
 if(value&&typeof value==='object')
  return '{'+Object.keys(value).sort().map(key=>JSON.stringify(key)+':'+canonical(value[key])).join(',')+'}';
 return JSON.stringify(value);
};
function create(){
 const protocol='fmai-ha-shadow-v1';
 const {publicKey,privateKey}=generateKeyPairSync('ed25519');
 const public_key=publicKey.export({format:'jwk'});
 const producer='p-'+hash(public_key.x).slice(0,24),epoch=randomUUID();
 const source_id='sensor.fmai_green_transport_selftest',at=new Date().toISOString();
 const event={event_type:'state_changed',time_fired:at,data:{entity_id:source_id}};
 const input=Buffer.from(canonical({type:'event',event}));
 const payload={protocol,producer,epoch,sequence:'1',event_type:event.event_type,source_id,
  context_id:null,source_at:at,received_at:at,event_sha256:hash(canonical(event)),
  input_sha256:hash(input),input_base64:input.toString('base64')};
 const signature=sign(null,Buffer.from(canonical(payload)),privateKey).toString('base64');
 const body=canonical({protocol,producer,epoch,batch:'1',frames:[{payload,signature}]});
 return {body,producer,epoch,public_key,sha256:hash(body)};
}
const data=process.env.FMAI_SELFTEST_DATA||'/data';
try{
 const file=join(data,'transport-selftest.json');
 if(!existsSync(file)){
  const temporary=file+'.tmp';
  writeFileSync(temporary,JSON.stringify(create()),{mode:0o600,flush:true});
  renameSync(temporary,file);
 }
 const {body,...proof}=JSON.parse(readFileSync(file,'utf8'));
 if(hash(body)!==proof.sha256)throw Error('bad local proof');
 const options=JSON.parse(readFileSync(join(data,'options.json'),'utf8'));
 if(!options.origin){
  console.log('FMAI_GREEN_TRANSPORT_PIN '+JSON.stringify(proof));
 }else{
  const url=new URL(options.origin);
  if(url.protocol!=='https:'||url.href!==url.origin+'/')throw Error('invalid origin');
  const headers={'content-type':'application/json'};
  if(options.access_client_id&&options.access_client_secret){
   headers['CF-Access-Client-Id']=options.access_client_id;
   headers['CF-Access-Client-Secret']=options.access_client_secret;
  }
  const response=await fetch(new URL('/api/sensors/ha-journal/validate',url),{
   method:'POST',headers,body,redirect:'manual',signal:AbortSignal.timeout(8000),
  });
  if(response.status!==200){
   console.log('FMAI_GREEN_TRANSPORT_HTTP '+response.status);
   process.exitCode=1;
  }else{
   const result=await response.json();
   if(result.ok!==true||result.sha256!==proof.sha256||result.first!=='1'||result.last!=='1'||
      result.source_ack!==false)throw Error('unexpected response');
   console.log('FMAI_GREEN_TRANSPORT_PASS '+proof.sha256);
  }
 }
}catch{
 console.error('FMAI_GREEN_TRANSPORT_FAILED');
 process.exitCode=1;
}
