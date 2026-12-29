const {chromium}=require('playwright'),assert=require('node:assert/strict');
const base='http://localhost:8050', mode=process.argv[2];
const api=async(path,token,body)=>{let r=await fetch('http://127.0.0.1:8000/v1/'+path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})},body:body?JSON.stringify(body):undefined});let j=await r.json(); if(!r.ok)throw Error(path+' '+r.status+' '+JSON.stringify(j).slice(0,120));return j};
(async()=>{
const b=await chromium.launch({channel:'chrome',headless:true});
try{
const run=async role=>{
let email=role+'@supplypulse.io',password=role[0].toUpperCase()+role.slice(1)+'Pass!2026';
const t=(await api('auth/login',null,{username:email,password})).access_token;
let status=await api('streaming/workspace',t); console.log(role,status);assert.equal(status.mode,mode);
let p=await b.newPage({viewport:{width:1440,height:950}});p.setDefaultTimeout(35000);
p.on('pageerror',e=>{ console.error(role,e.message);process.exitCode=1 });p.on('response',r=>{if(r.status()>=500){console.error(role,r.status());process.exitCode=1}});
try{
await p.goto(base+'/login'); await p.fill('#login-username',email);await p.fill('#login-password',password);await p.click('#btn-login-submit');
await p.locator('#mode-status').filter({hasText:status.day}).waitFor();
await p.waitForSelector('#overview-warehouse');
if(role!=='admin')await assert.rejects(api('streaming/workspace/speed?epoch='+status.epoch,t,{}),/403/);
const data=await api('overview',t);assert.equal(data.stockpoints_scored,data.stockpoints_total);assert.ok(data.stockpoints_total>=64);assert.equal(data.suppliers_scored,61);assert.equal(data.warehouses.length,9);
let total=0;
for(const w of data.warehouses){
let id=w.warehouse_id;let o=await api('overview?warehouse_id='+id,t);assert.equal(o.as_of_date,status.day);assert.equal(o.warehouse_id,id);assert.equal(o.stockpoints_scored,o.stockpoints_total);assert.ok(o.stockpoints_scored>0);total+=o.stockpoints_scored;
await p.selectOption('#overview-warehouse',id);await p.click('.ov-apply');await p.waitForURL('**/*warehouse_id='+id+'*');await p.waitForSelector('.ov-queue');assert.equal(await p.inputValue('#overview-warehouse'),id);assert.match(await p.innerText('#overview-metrics'),new RegExp(o.stockpoints_scored+' of '+o.stockpoints_total+' stockpoints'));console.log(role,id,'OK')
}
assert.equal(total,data.stockpoints_total);
let links=await p.locator('.desktop-nav a').evaluateAll(es=>es.map(e=>[e.innerText,e.pathname]));assert.equal(links.length,{admin:13,manager:11,planner:11,viewer:9}[role]);
for(let [name,path] of links){await p.locator('.desktop-nav a[href="'+path+'"]').first().click();await p.waitForFunction(n=>document.querySelector('.sp-breadcrumb strong')?.textContent===n,name);await p.waitForFunction(()=>document.querySelector('main')?.innerText.trim().length>15);let body=await p.innerText('main');assert.doesNotMatch(body,/403 Forbidden|API not reachable|Internal Server Error/i);if(path==='/app/health')assert.equal(await p.locator('#mode-switch').count(),Number(role==='admin'));console.log(role,name)}
}catch(e){console.log(role,p.url(),(await p.innerText('body')).slice(0,850));throw e}
finally{await p.close()}
};
let res=await Promise.allSettled((['admin','viewer','planner','manager']).map(run));for(let x of res)if(x.status==='rejected'){console.error(x.reason);process.exitCode=1}
}finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
