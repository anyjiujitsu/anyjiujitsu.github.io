// Dedicated PROD-only Queue consumer. No HTTP, cron, Muse token or Git contents access.
const BUCKET = 'anyjj-events-inbox-prod';
const QUEUE = 'anyjj-events-publish-prod';
const PREFIX = 'approved/v2/';
const KEY = /^approved\/v2\/[a-f0-9]{64}\.json$/;
const API = 'https://api.github.com/repos/anyjiujitsu/anyjiujitsu.github.io/actions';
const CHECK_DELAY = 60;
const MAX_CHECKS = 15;
const MAX_DISPATCHES = 3;
const MAX_KEYS = 100;
const createActions = new Set(['PutObject','CopyObject','CompleteMultipartUpload']);
function validKey(k) { return typeof k === 'string' && KEY.test(k); }
function validCheck(b) {
  return b?.kind === 'verify-prod-publication-v1' &&
    Number.isSafeInteger(b.runId) && b.runId > 0 &&
    Number.isInteger(b.dispatches) && b.dispatches >= 1 && b.dispatches <= MAX_DISPATCHES &&
    Number.isInteger(b.checks) && b.checks >= 0 && b.checks <= MAX_CHECKS &&
    Array.isArray(b.keys) && b.keys.length > 0 && b.keys.length <= MAX_KEYS && b.keys.every(validKey);
}
function notification(b) {
  return b?.bucket === BUCKET && createActions.has(b.action) && validKey(b.object?.key);
}
async function pendingKeys(env) {
  const keys = new Set();
  let cursor;
  // The Python reader refuses >250 pending objects; bound this lookup as well.
  for (let pageNo=0; pageNo<3; pageNo++) {
    const page=await env.EVENTS_INBOX.list({prefix:PREFIX,limit:1000,...(cursor?{cursor}:{})});
    for (const obj of page.objects) if (validKey(obj.key)) keys.add(obj.key);
    if (!page.truncated) return keys;
    if (!page.cursor || page.cursor === cursor) break;
    cursor=page.cursor;
  }
  throw Error('Pending inbox listing exceeded safety bound');
}
async function github(env, fetcher, path, init={}) {
  const r=await fetcher(API+path,{
    ...init, redirect:'error',
    headers:{'Authorization':'Bearer '+env.EVENTS_ACTIONS_TOKEN,
      'Accept':'application/vnd.github+json','Content-Type':'application/json',
      'X-GitHub-Api-Version':'2026-03-10','User-Agent':'ANYJJ-PROD-Events-Trigger'}
  });
  if (r.status!==200) {
    console.error('PROD GitHub API returned',r.status);
    throw Error('GitHub API unsuccessful');
  }
  return await r.json();
}
async function dispatch(env, fetcher, keys, dispatches) {
  const result=await github(env,fetcher,'/workflows/events-inbox-publish.yml/dispatches',{
    method:'POST',body:JSON.stringify({ref:'main',inputs:{mode:'publish'}})
  });
  if (!Number.isSafeInteger(result.workflow_run_id)||result.workflow_run_id<=0)
    throw Error('Missing GitHub run ID');
  // Ack source notifications only after durable delayed verification is queued.
  await env.EVENTS_TRIGGER_QUEUE.send({kind:'verify-prod-publication-v1',
    runId:result.workflow_run_id,dispatches,checks:0,keys},{delaySeconds:CHECK_DELAY});
  console.log('PROD publisher dispatched',result.workflow_run_id,'for',keys.length,'pending deliveries');
}
// Report a definitively exhausted verification chain, not a network timeout.
// The private marker is subordinate to a later committed receipt. Keep the
// active object and existing DLQ behavior so a manual or later run can recover.
async function recordExhausted(env,keys) {
  for (const key of keys) {
    const delivery_id=key.slice(PREFIX.length,-5);
    if (await env.EVENTS_INBOX.head('status/v2/'+delivery_id+'.json')) continue;
    if (!await env.EVENTS_INBOX.head(key)) continue;
    await env.EVENTS_INBOX.put('failed/v2/'+delivery_id+'.json',JSON.stringify({
      schema:1,environment:'prod',delivery_id,reason:'publisher_retry_limit_reached',
      recorded_at:new Date().toISOString()
    }),{onlyIf:new Headers({'If-None-Match':'*'}),httpMetadata:{contentType:'application/json'}});
  }
}
export async function consume(batch,env,fetcher=fetch) {
  if (batch.queue!==QUEUE || env.EVENTS_AUTOMATION_ENABLED!=='true' ||
      !env.EVENTS_ACTIONS_TOKEN || !env.EVENTS_INBOX || !env.EVENTS_TRIGGER_QUEUE) {
    console.error('PROD events queue not enabled or configured');
    batch.retryAll({delaySeconds:120});
    return;
  }
  const arrivals=[];
  let pending;
  try { pending=await pendingKeys(env); }
  catch { batch.retryAll({delaySeconds:120}); return; }
  for (const message of batch.messages) {
    const b=message.body;
    if (notification(b)) {
      if (pending.has(b.object.key)) arrivals.push(message);
      else message.ack();
      continue;
    }
    if (!validCheck(b)) {
      // Ignore other bucket/prefix notifications; malformed own checks fail closed.
      if (b?.kind==='verify-prod-publication-v1') message.retry({delaySeconds:120});
      else message.ack();
      continue;
    }
    const keys=b.keys.filter(k=>pending.has(k));
    if (!keys.length) { message.ack(); continue; }
    try {
      const run=await github(env,fetcher,'/runs/'+b.runId);
      if (run.status!=='completed') {
        if (b.checks>=MAX_CHECKS) throw Error('Publisher still pending beyond verification window');
        await env.EVENTS_TRIGGER_QUEUE.send({...b,keys,checks:b.checks+1},{delaySeconds:CHECK_DELAY});
      } else {
        // Even a successful run may not have processed a later arrival or
        // may have archival disabled. The source key must actually be gone.
        if (b.dispatches>=MAX_DISPATCHES) {
          await recordExhausted(env,keys);
          throw Error('Publisher retry limit reached');
        }
        await dispatch(env,fetcher,keys,b.dispatches+1);
      }
      message.ack();
    } catch {
      console.error('PROD publication verification requires retry',b.runId);
      message.retry({delaySeconds:120});
    }
  }
  if (arrivals.length) {
    try {
      const keys=[...new Set(arrivals.map(m=>m.body.object.key))];
      await dispatch(env,fetcher,keys,1);
      for (const m of arrivals) m.ack();
    } catch {
      for (const m of arrivals) m.retry({delaySeconds:120});
    }
  }
}
export default {queue(batch,env) { return consume(batch,env); }};
