import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {timingSafeEqual} from 'node:crypto';
import {test} from 'node:test';

Object.defineProperty(crypto.subtle,'timingSafeEqual',{
  configurable:true,
  value:(a,b)=>timingSafeEqual(Buffer.from(a),Buffer.from(b))
});
const workerSource = readFileSync(new URL('../cloudflare/events-intake/worker.js', import.meta.url),'utf8');
const {default:worker,publicCsvContains} = await import('data:text/javascript;base64,' + Buffer.from(workerSource).toString('base64'));
const TOKEN = 'a'.repeat(64);
const HOST = 'https://anyjj-events-intake-prod.anynejiujitsu.workers.dev';
function fixture() {
  const url='https://www.instagram.com/p/Test123/';
  return {environment:'prod',schema_version:'2.0',source:'instagram-via-muse',run_date:'2026-12-23',
    generated_at:'2026-12-23T22:17:00-05:00',counts:{approved:2},
    events:[
      {candidate_id:url,source_url:url,approval_status:'approved',approved_at:'2026-12-23T21:00:00-05:00',section:'match',category:'Open Mat',event_name:'Example event',city:null,state:null,caption:'Example caption'},
      {candidate_id:url+'|Example afternoon|2026-12-24',source_url:url,approval_status:'approved',section:'possible',event_date_text:'Tomorrow afternoon',media_type:null}
    ]};
}
function setup() {
  const data=new Map();
  return {data,env:{MUSE_WEBHOOK_TOKEN:TOKEN,EVENTS_PROD_INTAKE_ENABLED:'true',EVENTS_INBOX:{
    async get(key) { return data.has(key)?{async json(){return data.get(key)}}:null; },
    async put(key,body,options) {
      assert.equal(options.onlyIf.get('If-None-Match'),'*');
      assert.equal(options.httpMetadata.contentType,'application/json');
      if(data.has(key)) return null;
      data.set(key,JSON.parse(body));
      return {key};
    }
  }}};
}
async function send(env,body=fixture(), options={}) {
  const {path='/v2/muse/approved',method='POST',token=TOKEN,contentType='application/json',origin=HOST,raw=false,headers={}}=options;
  const response=await worker.fetch(new Request(origin+path,{
    method,headers:{...(token===null?{}:{Authorization:'Bearer '+token}),'Content-Type':contentType,...headers},
    body:method==='POST'?(raw?body:JSON.stringify(body)):undefined
  }),env);
  return {status:response.status,body:await response.json(),headers:response.headers};
}
test('approved batch stores private evidence, including incomplete approved events',async()=>{
  const {env,data}=setup();
  const r=await send(env);
  assert.equal(r.status,201); assert.equal(r.body.duplicate,false); assert.equal(r.body.approved,2);
  const [key,record]=[...data][0];
  assert.match(key,/^approved\/v2\/[a-f0-9]{64}\.json$/);
  assert.equal(record.mode,'approved'); assert.equal(record.inbox_schema_version,2); assert.equal(r.body.stage,'received'); assert.equal(record.payload.events[0].state,null);
  assert.equal(record.payload.events[1].caption,null); assert.equal(record.payload.events[1].approved_at,null); assert.equal(record.payload.events[0].approval_status,'approved');
  assert.equal(r.headers.get('Cache-Control'),'no-store');
  assert.equal(r.body.payload,undefined);
});
test('reordered retry and changed generation time produce same immutable object',async()=>{
  const {env,data}=setup();
  const payload=fixture(); const first=await send(env,payload);
  const original=[...data.values()][0];
  payload.events.reverse(); payload.generated_at='2026-12-24T00:00:00-05:00';
  const retry=await send(env,payload);
  assert.equal(retry.status,200); assert.equal(retry.body.duplicate,true);
  assert.equal(retry.body.delivery_id,first.body.delivery_id); assert.equal(data.size,1);
  assert.deepEqual([...data.values()][0],original);
});
test('concurrent identical requests commit once',async()=>{
  const {env,data}=setup();
  const results=await Promise.all(Array.from({length:8},()=>send(env)));
  assert.equal(results.filter(r=>r.status===201).length,1);
  assert.equal(results.filter(r=>r.status===200).length,7); assert.equal(data.size,1);
});
test('changed data creates new batch while preserving candidate identity',async()=>{
  const {env,data}=setup();
  const payload=fixture();
  await send(env,payload); payload.events[0].city='Example City';
  await send(env,payload); assert.equal(data.size,2);
  assert.equal([...data.values()][0].payload.events[0].candidate_id,[...data.values()][1].payload.events[0].candidate_id);
});
test('test batch is isolated; previous candidate-export route and schema cannot write',async()=>{
  const {env,data}=setup(); const p=fixture(); p.schema_version='1.0';
  assert.equal((await send(env,p)).status,422);
  assert.equal((await send(env,p,{path:'/v2/muse/approved/test'})).status,422);
  assert.equal((await send(env,fixture(),{path:'/v1/muse'})).status,404);
  assert.equal(data.size,0);
  p.schema_version='2.0';
  const testResult=await send(env,p,{path:'/v2/muse/approved/test'});
  assert.equal(testResult.status,201); assert.equal(testResult.body.mode,'test');
  const realResult=await send(env,p);
  assert.equal(realResult.status,201); assert.equal(realResult.body.mode,'approved');
  assert.equal(data.size,2);
  assert.ok([...data.keys()].some(k=>k.startsWith('test/approved/v2/')));
  assert.ok([...data.keys()].some(k=>k.startsWith('approved/v2/')));
  assert.equal(testResult.body.delivery_id,realResult.body.delivery_id);
});
test('pending, declined, missing verdict, or mixed deliveries cannot write anything',async()=>{
  const {env,data}=setup();
  for(const verdict of ['declined','pending','possible','match','APPROVED',null,undefined]) {
    const p=fixture(); p.events[1].approval_status=verdict;
    for(const path of ['/v2/muse/approved','/v2/muse/approved/test']){
      const r=await send(env,p,{path});
      assert.equal(r.status,422); assert.equal(r.body.error,'event_not_approved');
    }
  }
  assert.equal(data.size,0);
});
test('legacy pre-approval envelope is never accepted, including on test endpoint',async()=>{
  const {env,data}=setup();
  const p={schema_version:'1.0-draft',source:'instagram-via-muse',run_date:'2026-12-23',generated_at:'2026-12-23T22:17:00-05:00',counts:{matched:1,possible:1},
    candidates:fixture().events.map(({approval_status,approved_at,...event})=>event)};
  for(const path of ['/v2/muse/approved','/v2/muse/approved/test']) assert.equal((await send(env,p,{path})).status,422);
  assert.equal(data.size,0);
});
test('authentication failures cannot write',async()=>{
  const {env,data}=setup();
  for (const token of [null,'b'.repeat(64),'a','a'.repeat(65)]) assert.equal((await send(env,fixture(),{token})).status,401);
  assert.equal(data.size,0);
});
test('fails closed without binding or valid token',async()=>{
  assert.equal((await send({})).status,503);
  const {env}=setup();
  assert.equal((await send({...env,MUSE_WEBHOOK_TOKEN:'bad'})).status,503);
  assert.equal((await send({...env,EVENTS_INBOX:undefined})).status,503);
});
test('no public reads, cross-environment host, or query strings',async()=>{
  const {env,data}=setup();
  assert.equal((await send(env,fixture(),{method:'GET'})).status,405);
  assert.equal((await send(env,fixture(),{path:'/approved/v2/x.json'})).status,404);
  assert.equal((await send(env,fixture(),{origin:'https://anyjj-events-intake-dev.anynejiujitsu.workers.dev'})).status,404);
  assert.equal((await send(env,fixture(),{path:'/v2/muse/approved?x=1'})).status,404);
  assert.equal(data.size,0);
});
test('authenticated ping is non-mutating',async()=>{
  const {env,data}=setup();
  assert.equal((await send(env,{}, {path:'/v2/ping'})).status,200);
  assert.equal((await send(env,{}, {path:'/v2/ping',token:null})).status,401);
  assert.equal(data.size,0);
});
test('strict JSON, content type, limits',async()=>{
  const {env,data}=setup();
  assert.equal((await send(env,fixture(),{contentType:'text/plain'})).status,415);
  assert.equal((await send(env,'{',{raw:true})).status,400);
  assert.equal((await send(env,'x'.repeat(1024*1024+1),{raw:true})).status,413);
  assert.equal((await send(env,fixture(),{headers:{'Content-Length':String(1024*1024+1)}})).status,413);
  assert.equal(data.size,0);
});
test('invalid source, counts, dates, IDs, fields and duplicates',async()=>{
  const {env,data}=setup();
  const mutations=[
    p=>p.source='other', p=>p.counts.approved=26, p=>p.run_date='2026-02-30',
    p=>p.generated_at='2026-12-23',p=>p.events[0].source_url='https://example.com/p/Test123/',
    p=>p.events[0].candidate_id='unstable-id',p=>p.events[1].candidate_id=p.events[0].candidate_id,
    p=>p.events[0].section='approved',p=>p.events[0].approved_at='not a date',p=>p.events[0].caption='<full caption text captured at scan time>',
    p=>p.events[0].post_created_at='<ISO timestamp captured at scan time>',
    p=>p.events[0].media_type='placeholder',p=>p.events[0].unknown='anything',
    p=>p.events[0].notes=42,p=>p.events[0].event_name='x'.repeat(513)
  ];
  for(const mutate of mutations){ const p=fixture();mutate(p);assert.equal((await send(env,p)).status,422); }
  assert.equal(data.size,0);
});
test('empty batch accepted as a receipt for a run with no approved events',async()=>{
  const {env,data}=setup(); const p=fixture();
  p.events=[]; p.counts={approved:0};
  const r=await send(env,p);assert.equal(r.status,201);assert.equal(r.body.approved,0);assert.equal(data.size,1);
});
test('storage failure returns retryable 503 rather than acknowledgement',async()=>{
  const {env}=setup();env.EVENTS_INBOX.put=async()=>{throw Error('storage failure')};
  const r=await send(env);assert.equal(r.status,503);assert.equal(r.body.ok,false);
});

test('queue opt-in emits only after durable approved R2 write',async()=>{
  const {env,data}=setup();const messages=[];
  env.EVENTS_AUTOMATION_ENABLED='true';
  env.EVENTS_TRIGGER_QUEUE={async send(message){
    assert.ok(data.has(message.object.key));
    messages.push(message);
  }};
  const r=await send(env);
  assert.equal(r.status,201);assert.equal(messages.length,1);
  assert.deepEqual(messages[0],{bucket:'anyjj-events-inbox-prod',action:'PutObject',object:{key:[...data.keys()][0]}});
  assert.equal((await send(env,fixture(),{path:'/v2/muse/approved/test'})).status,201);
  assert.equal((await send(env,{}, {path:'/v2/ping'})).status,200);
  assert.equal((await send(env,fixture(),{token:null})).status,401);
  assert.equal(messages.length,1);
});
test('queue failure retains immutable object and retry re-enqueues identical key',async()=>{
  const {env,data}=setup();const messages=[];
  env.EVENTS_AUTOMATION_ENABLED='true';
  env.EVENTS_TRIGGER_QUEUE={async send(){throw new Error('queue unavailable')}};
  const first=await send(env);
  assert.equal(first.status,503);assert.equal(data.size,1);
  const original=[...data.values()][0];
  env.EVENTS_TRIGGER_QUEUE={async send(m){messages.push(m)}};
  const retry=await send(env);
  assert.equal(retry.status,200);assert.equal(retry.body.duplicate,true);
  assert.equal(messages.length,1);assert.equal(data.size,1);
  assert.deepEqual([...data.values()][0],original);
});
test('missing queue binding fails retryably only on approved path when enabled',async()=>{
  const {env,data}=setup();env.EVENTS_AUTOMATION_ENABLED='true';
  assert.equal((await send(env)).status,503);assert.equal(data.size,1);
  assert.equal((await send(env,fixture(),{path:'/v2/muse/approved/test'})).status,201);
});
test('storage failure cannot enqueue and disabled producer never enqueues',async()=>{
  const {env}=setup();let requests=0;
  env.EVENTS_TRIGGER_QUEUE={async send(){requests++}};
  env.EVENTS_AUTOMATION_ENABLED='false';
  assert.equal((await send(env)).status,201);
  env.EVENTS_AUTOMATION_ENABLED='true';env.EVENTS_INBOX.put=async()=>{throw Error('write failed')};
  assert.equal((await send(env)).status,503);
  assert.equal(requests,0);
});

const PUBLIC='https://anyjiujitsu.github.io/events.csv';
const HEADER='EVENT,FOR,WHERE,CITY,STATE,DAY,DATE,MEMBER,NONMEMBER,PRESALE,CASH,VENMO,SIGN UP,LAT,LON,CREATED';
const IDENTITY=['Open Mat','Holiday Open Mat: 9AM','Example Academy','Whitman','Massachusetts','12/25/2026'];
const LINE='Open Mat,Holiday Open Mat: 9AM,Example Academy,Whitman,Massachusetts,Friday,12/25/2026,,,,,,,42,-71,12/24/2026';
const candidate=fixture().events[0].candidate_id;
const candidateHash=Buffer.from(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(candidate))).toString('hex');
function statusPath(delivery,cid=candidate) {
  return '/v2/muse/approved/status?'+new URLSearchParams({delivery_id:delivery,candidate_id:cid});
}
async function check(env,delivery,cid=candidate,opts={}) {
  return send(env,undefined,{method:'GET',path:statusPath(delivery,cid),...opts});
}
function addReceipt(data,delivery,state,extra={}) {
  data.set('status/v2/'+delivery+'.json',{
    schema:1,environment:'prod',delivery_id:delivery,candidates:{
      [candidateHash]:{state,reasons:[],row:IDENTITY,...extra}
    }
  });
}
test('status requires exact authenticated GET, both IDs and no extra parameters',async()=>{
  const {env,data}=setup();const first=await send(env);const id=first.body.delivery_id;
  assert.equal((await check(env,id,candidate,{token:null})).status,401);
  assert.equal((await check(env,id,candidate,{method:'POST'})).status,405);
  assert.equal((await check(env,id,candidate,{origin:'https://anyjj-events-intake-dev.anynejiujitsu.workers.dev'})).status,404);
  assert.equal((await check(env,'x')).status,400);
  assert.equal((await send(env,undefined,{method:'GET',path:statusPath(id)+'&candidate_id=duplicate'})).status,400);
  assert.equal((await check(env,id)).body.publication_status,'pending');
  assert.equal((await check(env,id,'different')).status,404);
  assert.equal(data.size,1);
});
test('test receipt never resolves through status path',async()=>{
  const {env}=setup();const r=await send(env,fixture(),{path:'/v2/muse/approved/test'});
  assert.equal((await check(env,r.body.delivery_id)).status,404);
});
test('held status includes readable reason even after source archive disappears',async()=>{
  const {env,data}=setup();const id='b'.repeat(64);
  addReceipt(data,id,'held',{reasons:['directory_location_conflict','multiple_or_range_dates']});
  const r=await check(env,id);
  assert.equal(r.body.publication_status,'held');
  assert.match(r.body.reason,/location differs/);
  assert.match(r.body.reason,/multiple dates/);
  assert.equal(r.body.delivery_id,id);assert.equal(r.body.candidate_id,candidate);
  assert.equal(r.body.row,undefined);assert.equal(r.headers.get('Cache-Control'),'no-store');
  assert.equal((await check(env,id,'other')).status,404);
});
test('public CSV exact match respects commas, quotes, newlines and dates',()=>{
  assert.equal(publicCsvContains(HEADER+'\n'+LINE+'\n',IDENTITY),true);
  assert.equal(publicCsvContains(HEADER+'\r\n'+LINE+'\r\n',IDENTITY),true);
  assert.equal(publicCsvContains(HEADER+'\n'+LINE,IDENTITY),true);
  assert.equal(publicCsvContains(HEADER+'\n'+LINE,IDENTITY.with(5,'12/26/2026')),false);
  const quoted=LINE.replace('Holiday Open Mat: 9AM','"Holiday, ""Open Mat""\n9AM"');
  assert.equal(publicCsvContains(HEADER+'\n'+quoted+'\n',IDENTITY.with(1,'Holiday, "Open Mat"\n9AM')),true);
  assert.throws(()=>publicCsvContains('OTHER,HEADER\n'+LINE,IDENTITY));
});
test('commit is pending until exact event reaches deployed CSV; already published also verified',async()=>{
  const {env,data}=setup();const id='c'.repeat(64);
  addReceipt(data,id,'committed');
  const originalFetch=globalThis.fetch;
  try {
    globalThis.fetch=async (url,opts)=>{
      assert.equal(url,PUBLIC);assert.equal(opts.cache,'no-store');assert.equal(opts.redirect,'error');
      assert.equal(opts.headers.Authorization,undefined);
      return new Response(HEADER+'\n'+LINE.replace('12/25/2026','12/26/2026'));
    };
    assert.equal((await check(env,id)).body.publication_status,'pending');
    globalThis.fetch=async()=>{throw Error('network error')};
    assert.equal((await check(env,id)).body.publication_status,'pending');
    globalThis.fetch=async()=>new Response(HEADER+'\n'+LINE+'\n');
    assert.equal((await check(env,id)).body.publication_status,'published');
    addReceipt(data,id,'already_committed');
    assert.equal((await check(env,id)).body.publication_status,'already_published');
  } finally { globalThis.fetch=originalFetch; }
});
test('confirmed exhausted attempt is failed, but a later receipt wins',async()=>{
  const {env,data}=setup();const first=await send(env);const id=first.body.delivery_id;
  data.set('failed/v2/'+id+'.json',{schema:1,environment:'prod',delivery_id:id,reason:'publisher_retry_limit_reached'});
  assert.equal((await check(env,id)).body.publication_status,'failed');
  addReceipt(data,id,'held',{reasons:['no_exact_directory_match']});
  assert.equal((await check(env,id)).body.publication_status,'held');
});
test('same candidate with two different deliveries returns distinct outcomes',async()=>{
  const {env,data}=setup();const id='e'.repeat(64),id2='f'.repeat(64);
  addReceipt(data,id,'held',{reasons:['host_name_differs_from_directory']});
  addReceipt(data,id2,'held',{reasons:['directory_location_conflict']});
  assert.equal((await check(env,id)).body.reason_codes[0],'host_name_differs_from_directory');
  assert.equal((await check(env,id2)).body.reason_codes[0],'directory_location_conflict');
});

test('single held recovery includes parent in delivery identity and retries remain identical',async()=>{
  const {env,data}=setup();
  const p=fixture();
  p.events=p.events.slice(0,1); p.counts.approved=1;
  const normal=await send(env,p);
  p.recovery_of='a'.repeat(64);
  const recovery=await send(env,p);
  assert.equal(recovery.status,201);
  assert.notEqual(recovery.body.delivery_id,normal.body.delivery_id);
  assert.equal(data.get('approved/v2/'+recovery.body.delivery_id+'.json').payload.recovery_of,p.recovery_of);
  p.generated_at='2026-12-24T00:00:00Z';
  assert.equal((await send(env,p)).body.delivery_id,recovery.body.delivery_id);
  p.recovery_of='b'.repeat(64);
  assert.notEqual((await send(env,p)).body.delivery_id,recovery.body.delivery_id);
  p.events[0].approved_at='2026-12-24T00:01:00Z';
  assert.equal((await send(env,p)).status,201);
});

test('recovery rejects invalid parent, multiple candidates and missing approval timestamp',async()=>{
  const {env,data}=setup();
  const p=fixture(); p.recovery_of='a'.repeat(64);
  assert.equal((await send(env,p)).status,422);
  p.events=p.events.slice(0,1); p.counts.approved=1;
  for (const invalid of [null,'a','A'.repeat(64),{},123]) {
    p.recovery_of=invalid;
    assert.equal((await send(env,p)).status,422);
  }
  p.recovery_of='a'.repeat(64); delete p.events[0].approved_at;
  assert.equal((await send(env,p)).status,422);
  assert.equal(data.size,0);
});

const COMP='/v2/muse/competitions/';
const SNAPSHOT='discovery/v1/smoothcomp.json';
function competitionFixture() {
  const {data,env}=setup();
  const queue=[];
  env.EVENTS_AUTOMATION_ENABLED='true';
  env.EVENTS_TRIGGER_QUEUE={async send(message){queue.push(message);}};
  const now=new Date().toISOString();
  const shared={source:'smoothcomp',candidate_id:'smoothcomp:36615',
    listing_url:'https://naga.smoothcomp.com/en/event/36615',revision:'b'.repeat(64),
    fields:{event_name:'NAGA Grappling',instagram_link:'https://www.instagram.com/nagafighter/',
      event_date:'2030-04-10',city:'Newtown',state:'CT'}};
  const feed={ok:true,environment:'prod',schema_version:'1.0',source:'smoothcomp',
    generated_at:now,as_of:now.slice(0,10),calendar_count:3,regional_count:1,
    counts:{candidate:1},items:[{...structuredClone(shared),decision:'candidate',reasons:[],
      venue_coordinates:[41.39,-73.28]}]};
  data.set(SNAPSHOT,feed);
  const preview={...shared,category:'Comp',schema_version:'1.0',environment:'prod',approval_status:'preview'};
  const approved={...structuredClone(preview),approved_at:now,approval_status:'approved'};
  return {env,data,queue,feed,preview,approved};
}
test('competition feed is private, fixed-key and read-only',async()=>{
  const {env,data,queue,feed}=competitionFixture();
  const path=COMP+'feed',method='GET';
  assert.equal((await send(env,null,{method,path,token:null})).status,401);
  assert.equal((await send(env,null,{method,path:path+'?key=other'})).status,404);
  assert.equal((await send(env,{}, {path})).status,405);
  const res=await send(env,null,{method,path});
  assert.deepEqual(res.body,feed);
  assert.equal(res.headers.get('cache-control'),'no-store');
  assert.equal(data.size,1); assert.equal(queue.length,0);
  data.clear();
  assert.equal((await send(env,null,{method,path})).body.error,'feed_unavailable');
});
test('stale, wrong environment, inconsistent, duplicate and off-domain feeds fail closed',async()=>{
  for(const mutate of [
    f=>f.generated_at='2020-01-01T01:01:01Z',f=>f.environment='dev',
    f=>f.counts.candidate=3,f=>f.items[0].listing_url='https://example.com/en/event/36615',
    f=>{f.items.push(f.items[0]); f.regional_count=2; f.counts.candidate=2;}
  ]) {
    const {env,feed}=competitionFixture(); mutate(feed);
    assert.equal((await send(env,null,{path:COMP+'feed',method:'GET'})).status,503);
  }
});
test('preview cannot submit and approval is off by default',async()=>{
  const {env,data,queue,preview,approved}=competitionFixture();
  const path=COMP+'validate';
  const res=await send(env,preview,{path});
  assert.equal(res.status,200); assert.equal(res.body.stored,false); assert.equal(res.body.queued,false);
  assert.equal((await send(env,approved,{path})).status,422);
  assert.equal((await send(env,approved,{path:COMP+'approved'})).status,503);
  assert.equal((await send(env,approved)).status,422);
  env.COMPETITION_PUBLICATION_ENABLED='true';
  assert.equal((await send(env,preview,{path:COMP+'approved'})).status,422);
  assert.equal(data.size,1);assert.equal(queue.length,0);
});
test('incorrect listing, old revision, malformed fields and exclusions are never sent',async()=>{
  for(const mutate of [
    v=>v.revision='c'.repeat(64),v=>v.candidate_id='smoothcomp:9',v=>v.source='ibjjf',
    v=>v.environment='dev',v=>v.fields.event_name='=foo',v=>v.fields.city='',
    v=>delete v.listing_url,v=>delete v.revision,v=>v.fields.instagram_link=123,
    v=>v.fields.instagram_link='https://example.com/organizer/',
    v=>v.fields.event_date='2030-02-29',v=>v.fields.state='NY',v=>v.listing_url+='?x',
    v=>v.fields.instagram_link='https://www.instagram.com/p/abc/',v=>v.approval_status='pending',
    (v,f)=>{f.counts={existing:1};f.items[0].decision='existing';},
    (v,f)=>{f.counts={seen:1};f.items[0].decision='seen';}
  ]) {
    const {env,data,queue,feed,approved}=competitionFixture();
    env.COMPETITION_PUBLICATION_ENABLED='true';
    mutate(approved,feed);
    const res=await send(env,approved,{path:COMP+'approved'});
    assert.ok([409,422].includes(res.status));
    assert.equal(data.size,1);assert.equal(queue.length,0);
  }
});
test('possible match without organizer profile supports preview and explicit approval only',async()=>{
  const {env,data,queue,preview,approved,feed}=competitionFixture();
  env.COMPETITION_PUBLICATION_ENABLED='true';
  feed.counts={possible:1};feed.items[0].decision='possible';
  feed.items[0].fields.instagram_link=null;
  feed.items[0].reasons=['Verify organizer Instagram'];
  preview.fields.instagram_link=null;
  const result=await send(env,preview,{path:COMP+'validate'});
  assert.equal(result.status,200);
  assert.equal(result.body.stored,false);assert.equal(result.body.queued,false);
  assert.equal((await send(env,preview,{path:COMP+'approved'})).status,422);
  assert.equal(data.size,1);assert.equal(queue.length,0);
  approved.fields.instagram_link=null;
  const path=COMP+'approved';
  assert.equal((await send(env,approved,{path,token:null})).status,401);
  const first=await send(env,approved,{path});
  assert.equal(first.status,201);
  const key='approved/v2/'+first.body.delivery_id+'.json';
  assert.equal(data.get(key).payload.events[0].instagram_handle,null);
  assert.equal(queue[0].object.key,key);
  for(const missing of [undefined,'']) {
    approved.fields.instagram_link=missing;
    const retry=await send(env,approved,{path});
    assert.equal(retry.status,200);
    assert.equal(retry.body.delivery_id,first.body.delivery_id);
    assert.equal(retry.body.duplicate,true);
  }
  assert.equal(data.size,2);
  assert.equal((await send(env,null,{method:'GET',
    path:'/v2/muse/approved/status?delivery_id='+first.body.delivery_id+'&candidate_id='+encodeURIComponent(approved.candidate_id)})).body.publication_status,'pending');
});
test('competition approval is idempotent through feed changes and archival',async()=>{
  const {env,data,queue,approved,feed}=competitionFixture();
  env.COMPETITION_PUBLICATION_ENABLED='true';
  const path=COMP+'approved';
  const r=await send(env,approved,{path});
  assert.equal(r.status,201);
  const id=r.body.delivery_id;
  const key='approved/v2/'+id+'.json';
  assert.equal(queue[0].object.key,key);
  assert.equal(data.get(key).payload.source,'smoothcomp-via-muse');
  assert.deepEqual(data.get(key).payload.events[0].venue_coordinates,[41.39,-73.28]);
  feed.counts={existing:1};feed.items[0].decision='existing';
  const retry=await send(env,approved,{path});
  assert.equal(retry.status,200);assert.equal(retry.body.delivery_id,id);assert.equal(data.size,2);
  const status='/v2/muse/approved/status?delivery_id='+id+'&candidate_id=smoothcomp%3A36615';
  assert.equal((await send(env,null,{method:'GET',path:status})).body.publication_status,'pending');
  const cid=Buffer.from(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(approved.candidate_id))).toString('hex');
  data.delete(key);data.set('status/v2/'+id+'.json',{schema:1,environment:'prod',delivery_id:id,
    candidates:{[cid]:{state:'held',reasons:['past_event']}}});
  data.delete(SNAPSHOT);
  const n=queue.length;
  assert.equal((await send(env,approved,{path})).body.duplicate,true);
  assert.equal(queue.length,n);assert.equal(data.has(key),false);
  assert.equal((await send(env,null,{method:'GET',path:status})).body.publication_status,'held');
});
test('manual correction can supply a missing handle and drops old coordinates on city edit',async()=>{
  const {env,data,approved,feed}=competitionFixture();
  env.COMPETITION_PUBLICATION_ENABLED='true';
  feed.counts={possible:1};feed.items[0].decision='possible';
  feed.items[0].fields.instagram_link=null;
  approved.fields.city='New Haven';
  approved.recovery_of='d'.repeat(64);
  const r=await send(env,approved,{path:COMP+'approved'});
  assert.equal(r.status,201);
  const payload=data.get('approved/v2/'+r.body.delivery_id+'.json').payload;
  assert.equal(payload.events[0].venue_coordinates,undefined);
  assert.equal(payload.recovery_of,approved.recovery_of);
});
test('a queue error retries the identical stored record',async()=>{
  const {env,data,approved,queue}=competitionFixture();
  env.COMPETITION_PUBLICATION_ENABLED='true';
  const sendQueue=env.EVENTS_TRIGGER_QUEUE.send;
  env.EVENTS_TRIGGER_QUEUE.send=async()=>{throw Error('test queue error');};
  const path=COMP+'approved';
  assert.equal((await send(env,approved,{path})).status,503);
  assert.equal(data.size,2);
  const key=[...data.keys()].find(k=>k.startsWith('approved/'));
  const record=structuredClone(data.get(key));
  env.EVENTS_TRIGGER_QUEUE.send=sendQueue;
  data.delete(SNAPSHOT);
  const r=await send(env,approved,{path});
  assert.equal(r.status,200);
  assert.deepEqual(data.get(key),record);
  assert.equal(queue[0].object.key,key);
});

const IBJJF_SNAPSHOT='discovery/v1/ibjjf.json';
const IBJJF_FEED=COMP+'ibjjf/feed';
function ibjjfFixture() {
  const {env,data,queue,feed,preview,approved}=competitionFixture();
  const item={...feed.items[0],source:'ibjjf',candidate_id:'ibjjf:876001',
    listing_url:'https://ibjjf.com/events/boston-spring-international-open-ibjjf-jiu-jitsu-championship-2030',
    fields:{event_name:'IBJJF Boston Spring Open (GI)',instagram_link:'https://www.instagram.com/ibjjf/',
      city:'Boston',state:'MA',event_date:'2030-05-04'}};
  delete item.venue_coordinates;
  const ib={...feed,source:'ibjjf',items:[item],
    coverage:{future_count:3,published_count:2,verified_us_count:2,unresolved_location_count:0},
    unresolved_locations:[]};
  data.set(IBJJF_SNAPSHOT,ib);
  const v={...preview,source:item.source,candidate_id:item.candidate_id,
    listing_url:item.listing_url,revision:item.revision,fields:{...item.fields}};
  return {env,data,queue,feed,ib,preview:v,approved:{...v,approval_status:'approved',approved_at:approved.approved_at}};
}
test('IBJJF authenticated read-only feed is independent and accepts trustworthy zero',async()=>{
  const {env,data,queue,feed,ib}=ibjjfFixture();
  assert.equal((await send(env,null,{path:IBJJF_FEED,method:'GET',token:null})).status,401);
  assert.equal((await send(env,null,{path:IBJJF_FEED+'?source=other',method:'GET'})).status,404);
  assert.deepEqual((await send(env,null,{path:COMP+'feed',method:'GET'})).body,feed);
  assert.deepEqual((await send(env,null,{path:IBJJF_FEED,method:'GET'})).body,ib);
  ib.items=[];ib.counts={};ib.regional_count=0;
  assert.equal((await send(env,null,{path:IBJJF_FEED,method:'GET'})).status,200);
  ib.coverage.verified_us_count=0;
  assert.equal((await send(env,null,{path:IBJJF_FEED,method:'GET'})).status,503);
  data.delete(IBJJF_SNAPSHOT);
  assert.equal((await send(env,null,{path:IBJJF_FEED,method:'GET'})).body.error,'feed_unavailable');
  assert.deepEqual((await send(env,null,{path:COMP+'feed',method:'GET'})).body,feed);
  assert.equal(queue.length,0);assert.equal(data.size,1);
});
test('invalid IBJJF feed source, timestamps, identity and geographic coverage fail closed',async()=>{
  for(const mutate of [
    f=>f.source='smoothcomp',f=>f.generated_at='2020-01-01T00:00:00Z',
    f=>f.coverage.future_count=0,f=>f.items[0].candidate_id='smoothcomp:876001',
    f=>f.items[0].listing_url='https://ibjjf.com.evil.example/events/boston',
    f=>f.coverage.unresolved_location_count=1,f=>f.counts.candidate=2
  ]) {
    const {env,ib}=ibjjfFixture();mutate(ib);
    assert.equal((await send(env,null,{path:IBJJF_FEED,method:'GET'})).status,503);
  }
});
test('IBJJF validation is nonwriting; approval retains identity, status and exact retries',async()=>{
  const {env,data,queue,preview,approved,ib}=ibjjfFixture();
  const p=COMP+'validate', a=COMP+'approved';
  const checked=await send(env,preview,{path:p});
  assert.equal(checked.status,200);assert.equal(checked.body.stored,false);
  assert.equal(queue.length,0);assert.equal(data.size,2);
  assert.equal((await send(env,approved,{path:a})).status,503);
  env.COMPETITION_PUBLICATION_ENABLED='true';
  const r=await send(env,approved,{path:a});
  assert.equal(r.status,201);
  const key='approved/v2/'+r.body.delivery_id+'.json';
  assert.equal(data.get(key).payload.source,'ibjjf-via-muse');
  assert.equal(data.get(key).payload.events[0].candidate_id,approved.candidate_id);
  assert.equal(queue[0].object.key,key);
  const status='/v2/muse/approved/status?delivery_id='+r.body.delivery_id+'&candidate_id='+encodeURIComponent(approved.candidate_id);
  assert.equal((await send(env,null,{method:'GET',path:status})).body.publication_status,'pending');
  data.delete(IBJJF_SNAPSHOT);
  assert.equal((await send(env,approved,{path:a})).body.delivery_id,r.body.delivery_id);
});
test('source isolation, stale revisions, exclusions and unknown venue block new IBJJF submission',async()=>{
  for(const mutate of [
    v=>v.source='smoothcomp',v=>v.candidate_id='smoothcomp:36615',
    v=>v.candidate_id='ibjjf:999999',v=>v.listing_url='https://ibjjf.com/events/different',
    v=>v.revision='c'.repeat(64),v=>v.fields.state='',v=>v.environment='dev',
    (v,f)=>{f.items[0].decision='existing';f.counts={existing:1};}
  ]) {
    const {env,data,queue,approved,ib}=ibjjfFixture();env.COMPETITION_PUBLICATION_ENABLED='true';
    mutate(approved,ib);
    assert.ok([409,422].includes((await send(env,approved,{path:COMP+'approved'})).status));
    assert.equal(data.size,2);assert.equal(queue.length,0);
  }
});
test('calendar-only listing is reviewable with stable ID and manually corrected city/state',async()=>{
  const {env,ib,approved}=ibjjfFixture();
  ib.items[0].listing_url=approved.listing_url='https://ibjjf.com/events/calendar';
  ib.items[0].fields.state='';ib.items[0].decision='possible';ib.counts={possible:1};
  ib.items[0].reasons=['Verify venue state'];
  env.COMPETITION_PUBLICATION_ENABLED='true';
  assert.equal((await send(env,approved,{path:COMP+'approved'})).status,201);
});

test('production is disabled by default; no write or queue while disabled',async()=>{
  const {env,data}=setup(); delete env.EVENTS_PROD_INTAKE_ENABLED;
  let queued=0;env.EVENTS_AUTOMATION_ENABLED='true';env.EVENTS_TRIGGER_QUEUE={send:async()=>{queued++}};
  for(const path of ['/v2/muse/approved','/v2/muse/competitions/approved']){
    const r=await send(env,fixture(),{path});assert.equal(r.status,503);assert.equal(r.body.error,'production_intake_disabled');
  }
  assert.equal(data.size,0);assert.equal(queued,0);
  assert.equal((await send(env,{}, {path:'/v2/ping'})).status,200);
  assert.equal((await send(env,fixture(),{path:'/v2/muse/approved/test'})).status,201);
  assert.ok([...data.keys()].every(k=>k.startsWith('test/')));
  assert.equal(queued,0);
});
test('production rejects absent or DEV Instagram environment on both routes',async()=>{
  const {env,data}=setup();
  for(const value of [undefined,'dev','qa','PROD']){
    const p=fixture();p.environment=value;
    for(const path of ['/v2/muse/approved','/v2/muse/approved/test']){
      const r=await send(env,p,{path});assert.equal(r.status,422);assert.equal(r.body.error,'invalid_environment');
    }
  }
  assert.equal(data.size,0);
});

function storyFixture() {
  // Frozen ID uses the original date. The approved event date may be corrected.
  const p=fixture();
  p.source='instagram-story-via-muse';
  p.run_date='2026-12-27';
  p.generated_at='2026-12-28T16:46:43.024386+00:00';
  p.counts.approved=1;
  p.events=[{
    candidate_id:'story:faa_ct:2027-01-01:holiday-open-mat-1000am-saturday',
    approval_status:'approved',approved_at:'2026-12-28T16:37:08.251Z',
    section:'possible',category:'Open Mat',event_name:'Holiday Open Mat: 10:00AM',
    host_name:'Fighting Arts Academy CT',instagram_handle:'@faa_ct',city:'Milford',
    state:'Connecticut',event_date_text:'Sat 1/1/27 10:00AM-12:00PM',
    open_to_all:'Not stated',notes:'Weekday and date conflict; verify before publishing.',
    source_url:'https://www.instagram.com/faa_ct/',scraped_from:'[STORY_SCRAPE]',
    caption:null,post_created_at:null,media_type:'story'
  }];
  return p;
}
test('Story source supports isolated test, then approved PROD queue receipt and immutable retry',async()=>{
  const {env,data}=setup(); const messages=[];
  env.EVENTS_AUTOMATION_ENABLED='true';
  env.STORY_PUBLICATION_ENABLED='true';
  env.EVENTS_TRIGGER_QUEUE={async send(m){assert.ok(data.has(m.object.key));messages.push(m);}};
  const p=storyFixture();
  // Deliberately not a real submission. Normalization is handled by Python.
  const t=await send(env,p,{path:'/v2/muse/approved/test'});
  assert.equal(t.status,201);assert.equal(t.body.mode,'test');assert.equal(messages.length,0);
  const corrected=structuredClone(p);
  corrected.events[0].event_date_text='Saturday 01/02/2027 10:00AM-12:00PM';
  corrected.events[0].approved_at='2026-12-28T17:10:00Z';
  const r=await send(env,corrected);
  assert.equal(r.status,201);assert.equal(r.body.environment,'prod');
  assert.equal(messages.length,1);
  const stored=data.get(messages[0].object.key);
  assert.equal(stored.payload.source,'instagram-story-via-muse');
  assert.equal(stored.payload.events[0].candidate_id,p.events[0].candidate_id);
  assert.equal(stored.payload.events[0].caption,null);
  corrected.generated_at='2026-12-28T17:11:00Z';
  const retry=await send(env,corrected);
  assert.equal(retry.status,200);assert.equal(retry.body.duplicate,true);
  assert.equal(retry.body.delivery_id,r.body.delivery_id);
  assert.equal(data.size,2);assert.equal(messages.length,2);
  assert.equal((await check(env,r.body.delivery_id,p.events[0].candidate_id)).body.publication_status,'pending');
});
test('Story batches accept distinct frozen occurrence IDs from a shared profile',async()=>{
  const {env,data}=setup();const p=storyFixture();
  p.events.push({...p.events[0],candidate_id:'story:faa_ct:2027-01-03:holiday-open-mat-1200pm',
    event_date_text:'Sunday 01/03/2027 12PM',event_name:'Holiday Open Mat: 12PM'});
  p.counts.approved=2;
  assert.equal((await send(env,p,{path:'/v2/muse/approved/test'})).status,201);
  p.events[1].candidate_id=p.events[0].candidate_id;
  assert.equal((await send(env,p,{path:'/v2/muse/approved/test'})).body.error,'duplicate_candidate_id');
  assert.equal(data.size,1);
});
test('Story contract rejects invalid source, media, profile, approval, ID and mixed batches',async()=>{
  const {env,data}=setup();
  const cases=[
    p=>p.source='instagram-via-muse',
    p=>p.events[0].source_url='https://www.instagram.com/p/Test123/',
    p=>p.events[0].source_url='https://www.instagram.com/other/',
    p=>p.events[0].source_url+='\n',
    p=>p.events[0].source_url='https://www.instagram.com/faa_ct/?test=1',
    p=>p.events[0].source_url='https://example.com/faa_ct/',
    p=>p.events[0].instagram_handle='@other',
    p=>p.events[0].candidate_id='story:faa_ct:2027-02-30:test',
    p=>p.events[0].candidate_id='story:faa_ct:0000-01-01:test',
    p=>p.events[0].candidate_id='story:FAA_CT:2027-01-01:test',
    p=>p.events[0].candidate_id+='\n',
    p=>{p.events[0].candidate_id='story:stories:2027-01-01:test';p.events[0].instagram_handle='@stories';p.events[0].source_url='https://www.instagram.com/stories/';},
    p=>p.events[0].media_type='image',
    p=>p.events[0].media_type=null,
    p=>p.events[0].approved_at=null,
    p=>p.events[0].approval_status='pending',
    p=>{p.events.push(fixture().events[0]);p.counts.approved=2;}
  ];
  for(const mutate of cases) {
    const p=storyFixture();mutate(p);
    for(const path of ['/v2/muse/approved','/v2/muse/approved/test'])
      assert.equal((await send(env,p,{path})).status,422);
  }
  const post=fixture();post.events[0].media_type='story';
  assert.equal((await send(env,post)).status,422);
  assert.equal(data.size,0);
});


test('PROD Story rollout fails closed independently; only test storage allowed until enabled',async()=>{
  const {env,data}=setup();const messages=[];
  env.EVENTS_AUTOMATION_ENABLED='true';
  env.EVENTS_TRIGGER_QUEUE={async send(m){messages.push(m)}};
  const p=storyFixture();
  for (const flag of [undefined,'false','TRUE',true]) {
    env.STORY_PUBLICATION_ENABLED=flag;
    const r=await send(env,p);
    assert.equal(r.status,503);
    assert.equal(r.body.error,'story_publication_disabled');
  }
  assert.equal(data.size,0);
  assert.equal(messages.length,0);
  const t=await send(env,p,{path:'/v2/muse/approved/test'});
  assert.equal(t.status,201);
  assert.equal(messages.length,0);
  assert.ok([...data.keys()].every(k=>k.startsWith('test/')));
  // Existing feed approvals are not affected by the independent Story gate.
  env.STORY_PUBLICATION_ENABLED='false';
  assert.equal((await send(env,fixture())).status,201);
  assert.equal(messages.length,1);
  env.STORY_PUBLICATION_ENABLED='true';
  env.EVENTS_AUTOMATION_ENABLED='false';
  assert.equal((await send(env,p)).body.error,'story_publication_disabled');
  env.EVENTS_AUTOMATION_ENABLED='true';
  delete env.EVENTS_TRIGGER_QUEUE;
  assert.equal((await send(env,p)).body.error,'story_publication_disabled');
  env.EVENTS_TRIGGER_QUEUE={async send(m){messages.push(m)}};
  env.EVENTS_PROD_INTAKE_ENABLED='false';
  assert.equal((await send(env,p)).body.error,'production_intake_disabled');
  assert.equal(messages.length,1);
});

test('PROD Story rejects missing or DEV environment, including test route',async()=>{
  const {env,data}=setup();
  env.STORY_PUBLICATION_ENABLED='true';
  for(const v of ['dev','qa',undefined]) {
    const p=storyFixture();p.environment=v;
    for (const path of ['/v2/muse/approved','/v2/muse/approved/test']) {
      const r=await send(env,p,{path});
      assert.equal(r.status,422);
      assert.equal(r.body.error,'invalid_environment');
    }
  }
  assert.equal(data.size,0);
});
