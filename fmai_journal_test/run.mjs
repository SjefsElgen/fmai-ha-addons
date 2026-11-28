// Only a private /data namespace and synthetic verification fixtures are used.
import {readFileSync,writeFileSync,mkdirSync,existsSync,statfsSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
const root=process.env.FMAI_TEST_DATA||'/data',manifest=JSON.parse(readFileSync(new URL('./bundle-manifest.json',import.meta.url),'utf8'));
for(const [name,digest]of Object.entries(manifest.files))if(createHash('sha256').update(readFileSync(new URL(name,import.meta.url))).digest('hex')!==digest)throw Error('SELFTEST_BUNDLE_INTEGRITY');
mkdirSync(root,{recursive:true,mode:0o700});
const resultFile=join(root,'fmai-journal-selftest-v2-result.json');
if(existsSync(resultFile)){
 const old=JSON.parse(readFileSync(resultFile,'utf8'));
 if(old.bundle_sha256!==manifest.bundle_sha256)throw Error('SELFTEST_PREVIOUS_RESULT_DIFFERENT_BUNDLE');
 console.log(JSON.stringify(old,null,2));process.exit(old.status==='pass'?0:1);
}
const disk=statfsSync(root,{bigint:true});if(disk.bavail*disk.bsize<512n*1024n*1024n)throw Error('SELFTEST_DISK_RESERVE');
const temp=join(root,'synthetic-fixtures');mkdirSync(temp,{recursive:true,mode:0o700});
const summaries=[];
const resourceReporter=`import {writeFileSync} from 'node:fs';
process.on('exit',()=>{const r=process.resourceUsage();writeFileSync(process.env.FMAI_SELFTEST_USAGE_FILE,JSON.stringify({rss_kib:r.maxRSS,user_cpu_ms:r.userCPUTime/1000,system_cpu_ms:r.systemCPUTime/1000}),{mode:0o600});});`;
const preload='data:text/javascript,'+encodeURIComponent(resourceReporter);

for(const file of ['journal.test.mjs','publisher.test.mjs','tools/ha-green-journal/live/ha-shadow.test.mjs']){
 const usageFile=join(temp,file.split('/').at(-1)+'.usage.json');
 const env={...process.env,TMPDIR:temp,FMAI_SELFTEST_USAGE_FILE:usageFile};delete env.NODE_TEST_CONTEXT;
 const started=performance.now();
 const r=spawnSync(process.execPath,['--import',preload,new URL(file,import.meta.url).pathname],{env,encoding:'utf8',timeout:60000,maxBuffer:1024*1024});
 const resources=existsSync(usageFile)?JSON.parse(readFileSync(usageFile,'utf8')):null;
 process.stdout.write(r.stdout||'');process.stderr.write(r.stderr||'');
 summaries.push({suite:file,exit_code:r.status,signal:r.signal||null,passed:r.status===0,elapsed_ms:Math.round(performance.now()-started),resources});
}
const endDisk=statfsSync(root,{bigint:true});
const certificate={schema:1,status:summaries.every(s=>s.passed)?'pass':'fail',checked_at:new Date().toISOString(),bundle_sha256:manifest.bundle_sha256,node:process.version,architecture:process.arch,platform:process.platform,synthetic_only:true,sensor_capture_enabled:false,broker_changed:false,r2_uploader_enabled:false,source_ack_authority:false,power_loss_tested:false,disk_before_available_bytes:String(disk.bavail*disk.bsize),disk_after_available_bytes:String(endDisk.bavail*endDisk.bsize),suites:summaries};
writeFileSync(resultFile,JSON.stringify(certificate,null,2)+'\n',{mode:0o600,flag:'wx'});
console.log('FMAI_JOURNAL_TEST_RESULT\n'+JSON.stringify(certificate,null,2));
process.exitCode=certificate.status==='pass'?0:1;
