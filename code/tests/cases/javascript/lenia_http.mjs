import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';
import {pathToFileURL} from 'node:url';
import {runInNewContext} from 'node:vm';
const publicRoot=path.resolve(process.argv[2]);
const artifacts=path.resolve(process.argv[3]);
const build=JSON.parse(fs.readFileSync(process.argv[4],'utf8'));
// Simulate the LAN HTTP environment in which WebCrypto is unavailable.
const descriptor=Object.getOwnPropertyDescriptor(globalThis,'crypto');
Object.defineProperty(globalThis,'crypto',{configurable:true,value:undefined});
try {
 const helper=fs.readFileSync(path.join(publicRoot,'sha256.js'),'utf8');
 const {sha256}=await import('data:text/javascript;base64,'+Buffer.from(helper).toString('base64'));
 const {verifyClip}=await import(pathToFileURL(path.join(publicRoot,'viewer.js')));
 const digest=bytes=>createHash('sha256').update(bytes).digest('hex');
 for(const length of [0,3,55,56,63,64,65,1024]){
  const bytes=Uint8Array.from({length},(_,i)=>i%251);
  assert.equal(await sha256(bytes),digest(bytes));
 }
 const catalogue=JSON.parse(fs.readFileSync(path.join(publicRoot,'catalog.json')));
 assert.ok(catalogue.length>0,'The replay fixture must exercise real clip records');
 for(const entry of catalogue){
  const record=JSON.parse(fs.readFileSync(path.join(publicRoot,entry.offlineClip)));
  const payload=JSON.parse(fs.readFileSync(path.join(publicRoot,record.framesFile)));
  const bytes=Buffer.from(payload.data,'base64');
  assert.ok(bytes.length>0 && record.width>0 && record.height>0 && record.steps.length>0);
  assert.equal(await sha256(bytes),record.sha256,entry.id);
  assert.equal(bytes.length,record.width*record.height*record.steps.length);
  assert.deepEqual(await verifyClip(record,payload),new Uint8Array(bytes));
  await assert.rejects(verifyClip({...record,width:record.width+1},payload),/verification failed/);
  bytes[0]^=1;
  assert.notEqual(await sha256(bytes),record.sha256,'Corrupt frames must still fail verification');
  await assert.rejects(verifyClip(record,{data:bytes.toString('base64')}),/verification failed/);
 }
 assert.equal(build.status,'ready');
 assert.ok(Object.keys(build.files).length>0,'The real builder must produce files');
 const artifact=path.join(artifacts,build.artifact_hash);
 assert.equal(digest(fs.readFileSync(path.join(artifact,'artifact.json'))),build.artifact_hash);
 assert.deepEqual(JSON.parse(fs.readFileSync(path.join(artifact,'artifact.json'))),
  {entries:build.entries,files:build.files});
 for(const [name,meta] of Object.entries(build.files)){
  const bytes=fs.readFileSync(path.join(artifact,'files',name));
  assert.equal(digest(bytes),meta.sha256,name);assert.equal(bytes.length,meta.size,name);
 }
 assert.deepEqual(fs.readFileSync(path.join(artifact,'files/viewer.js')),fs.readFileSync(path.join(publicRoot,'viewer.js')));
 assert.deepEqual(fs.readFileSync(path.join(artifact,'files/sha256.js')),Buffer.from(helper));
 // JSON is converted into Worker assets by the actual application build.
 // Execute each resulting worker and verify its complete payload, so the
 // packaged clips cannot silently diverge from the checked source clips.
 for(const name of fs.readdirSync(publicRoot).filter(name=>name.endsWith('.json'))){
  const asset=name.replace(/\.json$/,'.js');
  assert.ok(build.files[asset],asset);
  let delivered,closed=false;
  const self={postMessage:data=>{delivered=data;},close:()=>{closed=true;}};
  runInNewContext(fs.readFileSync(path.join(artifact,'files',asset),'utf8'),{self});
  self.onmessage();
  assert.equal(closed,true,asset);
  assert.deepEqual(JSON.parse(JSON.stringify(delivered)),JSON.parse(fs.readFileSync(path.join(publicRoot,name))));
 }
 console.log(`HTTP hashing: 8 lengths; ${catalogue.length} valid/corrupt/dimension clips; ${Object.keys(build.files).length} built artifact files passed.`);
} finally {
 if(descriptor)Object.defineProperty(globalThis,'crypto',descriptor);else delete globalThis.crypto;
}
