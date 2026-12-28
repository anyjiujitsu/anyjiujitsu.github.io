import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const src=await readFile(new URL('../cloudflare/events-trigger/worker.js',import.meta.url),'utf8');
const {consume}=await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'));
const key='approved/v2/'+'a'.repeat(64)+'.json';
const key2='approved/v2/'+'b'.repeat(64)+'.json';
const note=k=>({bucket:'anyjj-events-inbox-prod', action:'PutObject',object:{key:k}});
function message(body) { return {body,acked:false,retried:false,ack(){this.acked=true},retry(){this.retried=true}}; }
function setup(keys=[key,key2],status=200) {
  const calls=[],sent=[],stored=new Map();
  let runStatus='in_progress';
  let current=keys;
  const env={EVENTS_AUTOMATION_ENABLED:'true',EVENTS_ACTIONS_TOKEN:'fake-test',
    EVENTS_INBOX:{async list(){return {objects:current.map(key=>({key})),truncated:false}},
      async head(key){return current.includes(key)||stored.has(key)?{key}:null},
      async put(key,body,opts){assert.equal(opts.onlyIf.get('If-None-Match'),'*');if(stored.has(key))return null;stored.set(key,JSON.parse(body));return {key}}},
    EVENTS_TRIGGER_QUEUE:{async send(body,opts){sent.push({body,opts})}}};
  const fake=async (url,opts)=>{calls.push({url,opts});return {status,async json(){return url.includes('/dispatches')?{workflow_run_id:42}:{status:runStatus,conclusion:'success'}}}};
  return {env,calls,sent,stored,fake,setRunStatus:s=>runStatus=s,setKeys:k=>current=k};
}
async function run(ctx,messages) {
  const batch={queue:'anyjj-events-publish-prod',messages,retryAll(){for(const m of messages)m.retry()}};
  await consume(batch,ctx.env,ctx.fake);
}
{
 const ctx=setup();const a=message(note(key)),b=message(note(key2)),duplicate=message(note(key));
 const test=message(note('test/'+key)),archived=message(note('processed/v2/'+'c'.repeat(64)+'.json'));
 await run(ctx,[a,b,duplicate,test,archived]);
 assert.equal(ctx.calls.length,1);assert.equal(ctx.calls[0].url,'https://api.github.com/repos/anyjiujitsu/anyjiujitsu.github.io/actions/workflows/events-inbox-publish.yml/dispatches');assert.deepEqual(JSON.parse(ctx.calls[0].opts.body),{ref:'main',inputs:{mode:'publish'}});
 assert.equal(ctx.sent.length,1);assert.equal(ctx.sent[0].opts.delaySeconds,60);assert.deepEqual(ctx.sent[0].body.keys,[key,key2]);
 assert.ok([a,b,duplicate,test,archived].every(m=>m.acked));
 const check=message(ctx.sent[0].body);await run(ctx,[check]);assert.ok(check.acked);assert.equal(ctx.sent[1].body.checks,1);
 ctx.setKeys([]);const complete=message(ctx.sent[1].body);await run(ctx,[complete]);assert.ok(complete.acked);assert.equal(ctx.calls.length,2);
}
{
 const ctx=setup([key],401);const a=message(note(key));await run(ctx,[a]);assert.ok(a.retried);assert.equal(ctx.sent.length,0);
}
{
 const ctx=setup();ctx.env.EVENTS_AUTOMATION_ENABLED='false';const a=message(note(key));await run(ctx,[a]);assert.ok(a.retried);assert.equal(ctx.calls.length,0);
}
{
 const ctx=setup();const other=message({...note(key),bucket:'anyjj-opens-live'});await run(ctx,[other]);assert.ok(other.acked);assert.equal(ctx.calls.length,0);
}
{
 const ctx=setup([key]);ctx.setRunStatus('completed');
 const check=message({kind:'verify-prod-publication-v1',runId:12,dispatches:1,checks:0,keys:[key]});
 await run(ctx,[check]);assert.ok(check.acked);assert.equal(ctx.calls.length,2);assert.equal(ctx.sent[0].body.dispatches,2);
 const final=message({...ctx.sent[0].body,dispatches:3});await run(ctx,[final]);assert.ok(final.retried);assert.equal(ctx.sent.length,1);
 assert.equal(ctx.stored.get('failed/v2/'+'a'.repeat(64)+'.json').reason,'publisher_retry_limit_reached');
 assert.equal(ctx.stored.size,1);
}
{
 const ctx=setup([key]);ctx.env.EVENTS_TRIGGER_QUEUE.send=async()=>{throw Error('queue failure')};
 const a=message(note(key));await run(ctx,[a]);assert.ok(a.retried);assert.ok(!a.acked);
}
{
 const ctx=setup([key]);ctx.setRunStatus('completed');
 ctx.stored.set('status/v2/'+'a'.repeat(64)+'.json',{schema:1});
 const final=message({kind:'verify-prod-publication-v1',runId:12,dispatches:3,checks:0,keys:[key]});
 await run(ctx,[final]);assert.ok(final.retried);assert.equal(ctx.stored.size,1);
}
{
 const ctx=setup([key]);
 const delayed=message({kind:'verify-prod-publication-v1',runId:12,dispatches:3,checks:15,keys:[key]});
 await run(ctx,[delayed]);assert.ok(delayed.retried);assert.equal(ctx.stored.size,0);
}
console.log('8 queue trigger scenarios passed');
