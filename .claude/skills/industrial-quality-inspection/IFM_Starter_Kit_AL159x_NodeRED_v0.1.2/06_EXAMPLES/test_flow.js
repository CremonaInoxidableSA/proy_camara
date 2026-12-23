const fs=require('fs'), assert=require('assert').strict;
const flow=require('./flow.json');
for(const n of flow)for(const port of n.wires||[])for(const id of port)assert(flow.some(x=>x.id===id));
const sim=flow.find(x=>x.type==='function').func;
assert.equal(sim,fs.readFileSync(__dirname+'/sim.js','utf8'));
const run=new Function('msg',sim);
for(const [scenario,alarm] of Object.entries({normal:'OK',alarm:'HIGH',offline:'COMM'})){
 const r=run({payload:scenario}).payload;
 assert.equal(r.alarm,alarm);assert.equal(r.ports.length,8);assert.equal(r.source,'SIM');
 if(scenario==='offline')assert.equal(r.ports[0].value,null);
}
const check=new Function('msg',fs.readFileSync(__dirname+'/validate_iot.js','utf8'));
for(const [code,cid,value,expected] of [[400,1,1,null],[200,1,0,0],[200,2,1,null]]){
 assert.equal(check({statusCode:200,expectedCid:1,payload:{code,cid,data:{value}}}).payload.value,expected);
}
console.log('OK · Node-RED / SIM / CID');
