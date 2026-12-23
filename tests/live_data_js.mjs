import assert from 'node:assert/strict';
import worker from '../cloudflare/opens-live/worker.js';
const base = 'https://example.test';
const key = 'rosters/' + 'a'.repeat(64) + '.json';
const nextKey = 'rosters/' + 'b'.repeat(64) + '.json';
let activeKey = key;
let fail = false;
let rosterFetches = 0;
let config = {enabled:true, competitions:[{id:'1',name:'Test'}],refresh_minutes:5};
const payload = {athletes:[{name:'Test athlete',result:''}]};
const manifest = () => ({schema:1,config,refresh_state:{},roster_key:activeKey});
const objects = new Map([['manifest.json',JSON.stringify(manifest())],[key,JSON.stringify(payload)]]);
const env = {OPENS_DATA:{
  async get(k) {return objects.has(k)?{body:objects.get(k),httpEtag:'"test"'}:null;},
  async head(k) {return this.get(k);}
}};
let response=await worker.fetch(new Request(base+'/manifest.json'),env);
assert.equal(response.status,200);
assert.equal(response.headers.get('Cache-Control'),'no-store');
assert.equal(response.headers.get('Access-Control-Allow-Origin'),'*');
response=await worker.fetch(new Request(base+'/'+key),env);
assert.match(response.headers.get('Cache-Control'),/immutable/);
assert.equal((await response.json()).athletes[0].name,'Test athlete');
assert.equal((await worker.fetch(new Request(base+'/manifest.json',{method:'PUT'}),env)).status,405);
assert.equal((await worker.fetch(new Request(base+'/secret.json'),env)).status,404);
assert.equal((await worker.fetch(new Request(base+'/manifest.json'),{OPENS_DATA:{get:async()=>{throw Error('offline')}}})).status,503);

globalThis.fetch = async (url,options) => {
  url=String(url);
  if (url.endsWith('live-data.json')) return Response.json({url:base});
  if (fail) return new Response(null,{status:503});
  if (url.endsWith('manifest.json')) return Response.json(manifest());
  if (url===base+'/'+activeKey) {
    rosterFetches++;return Response.json(payload);
  }
  throw Error('Unexpected fetch: '+url);
};
const api=await import('../opens/live-data.js?test=r2');
assert.equal(await api.isR2Backend(),true);
assert.equal((await api.readActiveConfig()).enabled,true);
let first=await api.readPublishedRoster();
assert.equal(first.key,key);assert.equal(rosterFetches,1);
assert.equal((await api.readPublishedRoster(first.key)).roster,null);
assert.equal(rosterFetches,1);
activeKey=nextKey;payload.athletes[0].result='WIN';
assert.equal((await api.readPublishedRoster(first.key)).roster.athletes[0].result,'WIN');
fail=true;
await assert.rejects(api.readPublishedRoster(nextKey),/503/);
fail=false;config.enabled=false;
assert.equal((await api.readActiveConfig()).enabled,false);
globalThis.fetch=async url=>{
  url=String(url);
  if(url.endsWith('live-data.json'))return Response.json({url:''});
  if(url.endsWith('config.json'))return Response.json(config);
  if(url.endsWith('athletes.json'))return Response.json(payload);
  throw Error('Unexpected legacy fetch');
};
const legacy=await import('../opens/live-data.js?test=legacy');
assert.equal(await legacy.isR2Backend(),false);
assert.equal((await legacy.readPublishedRoster()).roster.athletes[0].result,'WIN');
assert.equal((await legacy.readActiveConfig()).enabled,false);
console.log('PASS: read-only Worker, CORS, cache strategy, R2 manifest and roster, unchanged version skip, outage, legacy mode.');
