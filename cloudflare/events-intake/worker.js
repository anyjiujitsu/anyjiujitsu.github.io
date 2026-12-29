// ANY PROD only. Authenticated, private, append-only Muse approved-event intake.
// No GitHub credentials or public R2 reads. Authenticated publication feedback.
// Only status checks may fetch the fixed public PROD events.csv.
// Optional direct Queue notification after a durable approved-only write.
const HOST = 'anyjj-events-intake-prod.anynejiujitsu.workers.dev';
const SOURCE = 'instagram-via-muse';
const STORY_SOURCE = 'instagram-story-via-muse';
const STORY_ID = /^story:([a-z0-9_.]{1,30}):(\d{4}-\d{2}-\d{2}):[a-z0-9][a-z0-9_-]{0,255}$/;
const LIMIT = 1024 * 1024;
const MAX_EVENTS = 500;
const encoder = new TextEncoder();
const fields = {
  category: 128, event_name: 512, host_name: 512, instagram_handle: 128,
  city: 128, state: 128, event_date_text: 512, open_to_all: 128,
  notes: 8192, scraped_from: 512, caption: 32768,
  post_created_at: 64, media_type: 32, approved_at: 64
};
const owns = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
function response(status, data) {
  return new Response(JSON.stringify(data), {status, headers: {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'
  }});
}
class Invalid extends Error {
  constructor(code, status = 422) { super(code); this.status = status; }
}
function invalid(code, status) { throw new Invalid(code, status); }
function checkKeys(value, allowed, label) {
  if (!object(value) || Object.keys(value).some(k => !allowed.includes(k))) invalid(label);
}
function bounded(value, limit, label, nullable = false) {
  if (nullable && value == null) return null;
  if (typeof value !== 'string' || value.length > limit || (!nullable && !value.trim())) invalid(label);
  return value;
}
function validDate(s) {
  if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
  const d = new Date(s + 'T00:00:00.000Z');
  return Number.isFinite(+d) && d.toISOString().slice(0,10) === s;
}
function validTimestamp(s) {
  if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/.test(s)) return false;
  return validDate(s.slice(0,10)) && Number.isFinite(Date.parse(s)) &&
    Number(s.slice(11,13)) < 24 && Number(s.slice(14,16)) < 60 && Number(s.slice(17,19)) < 60;
}
function normalize(value) {
  checkKeys(value, ['schema_version','source','run_date','generated_at','counts','events','recovery_of'], 'invalid_envelope');
  if (value.schema_version !== '2.0') invalid('unsupported_schema');
  if (value.source !== SOURCE && value.source !== STORY_SOURCE) invalid('invalid_source');
  const story = value.source === STORY_SOURCE;
  if (!validDate(value.run_date)) invalid('invalid_run_date');
  if (!validTimestamp(value.generated_at)) invalid('invalid_generated_at');
  checkKeys(value.counts, ['approved'], 'invalid_counts');
  const {approved} = value.counts;
  if (!Number.isInteger(approved) || approved < 0 || approved > MAX_EVENTS) invalid('invalid_counts');
  if (!Array.isArray(value.events) || value.events.length > MAX_EVENTS) invalid('invalid_events');
  if (approved !== value.events.length) invalid('counts_do_not_match_events');
  const seen = new Set();
  const events = value.events.map(c => {
    checkKeys(c, ['candidate_id','approval_status','section','source_url',...Object.keys(fields)], 'invalid_event_fields');
    // Reject the entire delivery if any item is unapproved, missing its verdict, or malformed.
    // The authenticated Muse sender is the authority for user verdicts.
    if (c.approval_status !== 'approved') invalid('event_not_approved');
    const candidate_id = bounded(c.candidate_id, 2048, 'invalid_candidate_id');
    const source_url = bounded(c.source_url, 512, 'invalid_source_url');
    if (story) {
      // A Story screenshot has no durable post permalink. Its frozen ID
      // identifies the occurrence; the profile identifies the source account.
      const id = candidate_id.match(STORY_ID);
      if (!id || id[0] !== candidate_id || id[2].startsWith('0000-') || !validDate(id[2])) invalid('invalid_candidate_id');
      const profile = source_url.match(PROFILE);
      if (!validProfile(source_url) || profile[0] !== source_url || profile[1].toLowerCase() !== id[1])
        invalid('invalid_source_url');
      if (typeof c.instagram_handle !== 'string' ||
          c.instagram_handle.trim().replace(/^@/,'').toLowerCase() !== id[1])
        invalid('invalid_instagram_handle');
      if (c.media_type !== 'story') invalid('invalid_media_type');
      if (!validTimestamp(c.approved_at)) invalid('invalid_approved_at');
    } else {
      if (!/^https:\/\/www\.instagram\.com\/(?:p|reel|tv)\/[A-Za-z0-9_-]+\/$/.test(source_url)) invalid('invalid_source_url');
      if (candidate_id !== source_url && !(candidate_id.startsWith(source_url + '|') && candidate_id.slice(source_url.length + 1).trim())) invalid('invalid_candidate_id');
    }
    if (seen.has(candidate_id)) invalid('duplicate_candidate_id');
    seen.add(candidate_id);
    const section = c.section ?? null;
    if (section !== null && section !== 'match' && section !== 'possible') invalid('invalid_section');
    const normalized = {candidate_id, approval_status:'approved', section, source_url};
    for (const [key, size] of Object.entries(fields)) {
      normalized[key] = bounded(owns(c,key) ? c[key] : null, size, 'invalid_' + key, true);
    }
    if (normalized.approved_at !== null && !validTimestamp(normalized.approved_at)) invalid('invalid_approved_at');
    if (normalized.post_created_at !== null && !validTimestamp(normalized.post_created_at)) invalid('invalid_post_created_at');
    if (!story && normalized.media_type !== null && !['image','video','carousel','reel'].includes(normalized.media_type)) invalid('invalid_media_type');
    if (normalized.caption !== null && /^<full caption text captured at scan time/i.test(normalized.caption)) invalid('placeholder_caption');
    return normalized;
  });
  events.sort((a,b) => a.candidate_id < b.candidate_id ? -1 : a.candidate_id > b.candidate_id ? 1 : 0);
  if (owns(value,'recovery_of') &&
      (typeof value.recovery_of !== 'string' || !/^[a-f0-9]{64}$/.test(value.recovery_of) ||
       events.length !== 1 || !events[0].approved_at)) invalid('invalid_recovery_envelope');
  return {schema_version:'2.0', source:value.source, run_date:value.run_date,
    generated_at:value.generated_at, counts:{approved}, events,
    ...(owns(value,'recovery_of') ? {recovery_of:value.recovery_of} : {})};
}
async function digest(value) {
  return await crypto.subtle.digest('SHA-256', encoder.encode(value));
}
async function authorized(request, token) {
  const auth = request.headers.get('Authorization') || '';
  if (auth.length !== 71 || !auth.startsWith('Bearer ')) return false;
  const [a,b] = await Promise.all([digest(auth.slice(7)), digest(token)]);
  return crypto.subtle.timingSafeEqual(a,b);
}
async function readBody(request) {
  const contentLength = request.headers.get('Content-Length');
  if (contentLength && (!/^\d+$/.test(contentLength) || Number(contentLength) > LIMIT)) invalid('payload_too_large',413);
  if (!request.body) invalid('invalid_json',400);
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    for (;;) {
      const {value,done} = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > LIMIT) { await reader.cancel().catch(() => {}); invalid('payload_too_large',413); }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk,offset); offset += chunk.byteLength; }
  try { return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes)); }
  catch { invalid('invalid_json',400); }
}
// Only this fixed, public PROD data URL is fetched; never forward credentials.
const PUBLIC_CSV = 'https://anyjiujitsu.github.io/events.csv';
const CSV_FIELDS = ['EVENT','FOR','WHERE','CITY','STATE','DAY','DATE','MEMBER',
  'NONMEMBER','PRESALE','CASH','VENMO','SIGN UP','LAT','LON','CREATED'];
const ROW_INDEXES = [0,1,2,3,4,6];
const HEX = /^[a-f0-9]{64}$/;
const REASON = /^[a-z][a-z0-9_]{0,95}$/;
const REASON_TEXT = {
  competition_identity_conflict:'A similar competition already exists for this date and city. Check the listing and division.',
  invalid_competition_location:'Check the competition city and New England state.',
  multiple_or_range_dates:'The flyer contains multiple dates or a date range; approve each occurrence separately.',
  no_exact_directory_match:'The gym or organizer could not be matched to the directory.',
  directory_location_conflict:'The event location differs from the gym directory.',
  host_name_differs_from_directory:'The submitted gym name differs from the directory.',
  past_event:'The event date has already passed.',
  same_day_start_passed:'The event has already started.',
  same_day_start_unknown:'The event is today but its start time could not be confirmed.',
  recovery_requires_archived_hold:'A correction must refer to a verified earlier held delivery for this same event.',
  recovery_requires_new_approval:'This correction must have a fresh approval timestamp after the earlier delivery.',
  recovery_already_attempted_reapprove:'This exact correction was already held. Return to review and explicitly approve a fresh correction.',
  multiple_active_recovery_versions:'Multiple active versions of this event were received. Wait for them to be held, then approve one corrected version.',
  recovery_conflicting_held_source:'A separate held candidate references this occurrence. Resolve the duplicate before approving again.',
  recovery_requires_retention:'Recovery requires the PROD archive and ledger to be enabled.',
  previously_held_requires_resolution:'This event was previously held and requires explicit resolution.',
  delivery_version_differs_from_processed_event:'This delivery differs from the processed version of the event.',
  processed_row_missing_from_csv:'The event was processed previously, but its row is no longer present in the repository CSV.',
  publisher_retry_limit_reached:'Automatic publisher attempts ended without processing this delivery. The source remains in R2 for recovery.'
};
function reasonText(codes) {
  return codes.map(c=>REASON_TEXT[c] || (c.replace(/_/g,' ') + '.')).join(' ');
}
// RFC-style CSV, including escaped quotes, commas, CRLF and quoted newlines.
// Confirm the header as well as the exact six event identification fields.
export function publicCsvContains(text, expected) {
  text=text.replace(/^\uFEFF/,'');
  let row=[], field='', quoted=false, closed=false, first=true, found=false;
  function endRow() {
    row.push(field);
    if (first) {
      if (JSON.stringify(row)!==JSON.stringify(CSV_FIELDS)) throw Error('Unexpected public CSV header');
      first=false;
    } else if (row.length!==CSV_FIELDS.length) {
      throw Error('Malformed public CSV row');
    } else if (ROW_INDEXES.every((index,i)=>row[index]===expected[i])) {
      found=true;
    }
    row=[]; field=''; closed=false;
  }
  for (let i=0;i<text.length;i++) {
    const c=text[i];
    if (quoted) {
      if (c==='"') {
        if (text[i+1]==='"') { field+='"'; i++; }
        else { quoted=false; closed=true; }
      } else field+=c;
    } else if (c===',') {
      row.push(field); field=''; closed=false;
    } else if (c==='\r' || c==='\n') {
      if (c==='\r' && text[i+1]==='\n') i++;
      endRow();
      if (found) return true;
    } else if (c==='"' && !field && !closed) {
      quoted=true;
    } else {
      if (closed || c==='"') throw Error('Malformed public CSV quoting');
      field+=c;
    }
  }
  if (quoted) throw Error('Unclosed public CSV quote');
  if (field || row.length || closed) endRow();
  return found;
}
async function publicRowVisible(expected, fetcher=fetch) {
  if (!Array.isArray(expected) || expected.length!==ROW_INDEXES.length ||
      !expected.every(x=>typeof x==='string' && x.length<=512)) throw Error('Invalid receipt row');
  // Only a positive exact match confirms publication. A failed request,
  // delayed deployment, old CDN response or size limit cannot prove failure.
  const r=await fetcher(PUBLIC_CSV,{cache:'no-store',redirect:'error',headers:{Accept:'text/csv'}});
  if (!r.ok || !r.body) throw Error('Public CSV unavailable');
  const limit=2*1024*1024;
  if (Number(r.headers.get('Content-Length'))>limit) throw Error('Public CSV too large');
  const reader=r.body.getReader();
  const decoder=new TextDecoder('utf-8',{fatal:true});
  let total=0, text='';
  try {
    for (;;) {
      const {value,done}=await reader.read();
      if (done) break;
      total+=value.byteLength;
      if (total>limit) { await reader.cancel().catch(()=>{}); throw Error('Public CSV too large'); }
      text+=decoder.decode(value,{stream:true});
    }
    text+=decoder.decode();
  } finally { reader.releaseLock(); }
  return publicCsvContains(text,expected);
}
async function statusRecord(env,key) {
  const obj=await env.EVENTS_INBOX.get(key);
  if (!obj) return null;
  if (obj.size>8*1024*1024) throw Error('Invalid receipt size');
  return await obj.json();
}
async function publicationStatus(url,env) {
  const query=url.searchParams;
  if ([...query.keys()].length!==2 || query.getAll('delivery_id').length!==1 ||
      query.getAll('candidate_id').length!==1 ||
      !HEX.test(query.get('delivery_id') || '')) {
    return response(400,{ok:false,error:'invalid_status_query'});
  }
  const delivery_id=query.get('delivery_id'), candidate_id=query.get('candidate_id');
  if (typeof candidate_id!=='string' || !candidate_id.trim() || candidate_id.length>2048)
    return response(400,{ok:false,error:'invalid_candidate_id'});
  const cid=Array.from(new Uint8Array(await digest(candidate_id)),b=>b.toString(16).padStart(2,'0')).join('');
  const result=(publication_status,reason,reason_codes=[])=>response(200,{
    ok:true,environment:'prod',candidate_id,delivery_id,publication_status,reason,reason_codes
  });
  const receipt=await statusRecord(env,'status/v2/'+delivery_id+'.json');
  if (receipt) {
    if (receipt.schema!==1 || receipt.environment!=='prod' || receipt.delivery_id!==delivery_id ||
        !object(receipt.candidates)) throw Error('Invalid status receipt');
    const item=owns(receipt.candidates,cid)?receipt.candidates[cid]:null;
    if (!item) return response(404,{ok:false,error:'status_not_found'});
    if (item.state==='held') {
      if (!Array.isArray(item.reasons) || !item.reasons.length || !item.reasons.every(c=>typeof c==='string' && REASON.test(c)))
        throw Error('Invalid held reasons');
      return result('held',reasonText(item.reasons),item.reasons);
    }
    if (!['committed','already_committed'].includes(item.state)) throw Error('Invalid receipt state');
    try {
      if (await publicRowVisible(item.row)) return result(
        item.state==='committed'?'published':'already_published',
        'Confirmed in the published PROD events CSV.');
      return result('pending','Repository commit confirmed; waiting for the event on the PROD website.',['awaiting_website']);
    } catch {
      return result('pending','Repository commit confirmed; website verification temporarily unavailable.',['website_verification_unavailable']);
    }
  }
  // Only an actual approved delivery can return pending or failed. Test
  // objects, unknown IDs, and other candidates never resolve via this route.
  const active=await statusRecord(env,'approved/v2/'+delivery_id+'.json');
  if (active?.environment==='prod' && active.mode==='approved' && active.delivery_id===delivery_id &&
      Array.isArray(active.payload?.events) && active.payload.events.some(e=>e.candidate_id===candidate_id && e.approval_status==='approved')) {
    const failure=await statusRecord(env,'failed/v2/'+delivery_id+'.json');
    if (failure?.schema===1 && failure.environment==='prod' && failure.delivery_id===delivery_id &&
        failure.reason==='publisher_retry_limit_reached') {
      // A completed receipt always takes precedence over a prior failed attempt.
      // Check again in case a concurrent job wrote it while reading the inbox.
      if (await statusRecord(env,'status/v2/'+delivery_id+'.json')) return result('pending','Publication outcome is being finalized.');
      return result('failed',reasonText([failure.reason]),[failure.reason]);
    }
    return result('pending','Approved delivery received; awaiting publisher.',['awaiting_publisher']);
  }
  // An archive predating this feature may have no per-delivery receipt.
  return response(404,{ok:false,error:'status_not_found'});
}

// Private PROD competition discovery. All paths and storage keys are fixed.
const COMP_ROOT = '/v2/muse/competitions/';
const COMP_SOURCES = ['smoothcomp','ibjjf'];
const STATES = ['CT','MA','ME','NH','RI','VT'];
const PROFILE = /^https:\/\/www\.instagram\.com\/([a-zA-Z0-9_.]{1,30})\/$/;
const LISTING = /^https:\/\/(?:[a-z0-9-]+\.)?smoothcomp\.com\/en\/event\/([1-9][0-9]*)\/?$/;
const IBJJF_LISTING = /^https:\/\/ibjjf\.com\/events\/(?:calendar|[a-z0-9]+(?:-[a-z0-9]+)*)$/;
function validCompetitionIdentity(source,cid,url) {
  if (typeof url!=='string' || url.length>512 || typeof cid!=='string') return false;
  if (source==='smoothcomp') {
    const match=url.match(LISTING);
    return !!match && cid==='smoothcomp:'+match[1];
  }
  return source==='ibjjf' && /^ibjjf:[1-9][0-9]*$/.test(cid) && IBJJF_LISTING.test(url);
}
const EDITABLE = ['event_name','instagram_link','city','state','event_date'];
function plain(s,n) {
  return typeof s==='string' && s.length<=n && s.trim() && !/[\u0000-\u001f\u007f<>]/.test(s)
    && !/^[=+@-]/.test(s.trim());
}
function validProfile(s) {
  const m = typeof s==='string' && s.match(PROFILE);
  return m && !/^(?:p|reel|reels|tv|stories|explore|accounts)$/i.test(m[1])
    && !/(?:^\.|\.$|\.\.)/.test(m[1]);
}
async function competitionFeed(env,source) {
  if (!COMP_SOURCES.includes(source)) invalid('invalid_source');
  const obj = await env.EVENTS_INBOX.get(source==='ibjjf'
    ? 'discovery/v1/ibjjf.json' : 'discovery/v1/smoothcomp.json');
  if (!obj) invalid('feed_unavailable',503);
  if (obj.size>LIMIT) invalid('invalid_feed',503);
  const f = await obj.json();
  if (!object(f) || f.ok!==true || f.schema_version!=='1.0' || f.environment!=='prod'
      || f.source!==source || !validTimestamp(f.generated_at) || !validDate(f.as_of)
      || !Array.isArray(f.items) || (source==='smoothcomp' && !f.items.length) || f.items.length>2000
      || f.items.length!==f.regional_count || !object(f.counts)
      || !Number.isSafeInteger(f.calendar_count) || f.calendar_count<f.items.length)
    invalid('invalid_feed',503);
  if (source==='ibjjf') {
    const c=f.coverage, unresolved=f.unresolved_locations;
    if (!object(c) || !Number.isSafeInteger(c.future_count) || c.future_count<=0
      || c.future_count>f.calendar_count || !Number.isSafeInteger(c.published_count)
      || c.published_count<=0 || c.published_count>f.calendar_count
      || !Number.isSafeInteger(c.verified_us_count) || c.verified_us_count<=0
      || c.verified_us_count>c.future_count || !Number.isSafeInteger(c.unresolved_location_count)
      || c.unresolved_location_count<0 || !Array.isArray(unresolved)
      || unresolved.length!==c.unresolved_location_count || unresolved.length>2000
      || f.regional_count>c.future_count
      || c.verified_us_count+c.unresolved_location_count>c.future_count
      || !unresolved.every(u=>object(u) && typeof u.candidate_id==='string'
        && /^ibjjf:[1-9][0-9]*$/.test(u.candidate_id) && plain(u.event_name,512)
        && validDate(u.event_date) && plain(u.city,128) && plain(u.venue,512)))
      invalid('invalid_feed',503);
  }
  const age = Date.now()-Date.parse(f.generated_at);
  if (age < -300000 || age>36*3600000) invalid('feed_stale',503);
  const totals={candidate:0,possible:0,existing:0,seen:0}, ids=new Set();
  for (const i of f.items) {
    const v = i?.fields;
    if (!i || i.source!==source || !validCompetitionIdentity(source,i.candidate_id,i.listing_url)
        || ids.has(i.candidate_id) || typeof i.revision!=='string' || !HEX.test(i.revision)
        || !object(v) || !validDate(v.event_date) || typeof v.event_name!=='string'
        || !v.event_name.trim() || typeof v.city!=='string' || ![...STATES,''].includes(v.state)
        || !(v.instagram_link===null || validProfile(v.instagram_link))
        || !Array.isArray(i.reasons) || !i.reasons.every(r=>typeof r==='string')
        || typeof i.decision!=='string' || !owns(totals,i.decision)
        || (i.decision==='candidate' && (!v.instagram_link || !v.city.trim() || !v.state))
        || (owns(i,'venue_coordinates') && (!Array.isArray(i.venue_coordinates)
            || i.venue_coordinates.length!==2 || !i.venue_coordinates.every(Number.isFinite)
            || i.venue_coordinates[0]<40.95 || i.venue_coordinates[0]>47.55
            || i.venue_coordinates[1]<-73.6 || i.venue_coordinates[1]>-66.8)))
      invalid('invalid_feed',503);
    ids.add(i.candidate_id);
    totals[i.decision]++;
  }
  if (Object.keys(f.counts).some(k=>!owns(totals,k)) ||
      Object.keys(totals).some(k=>totals[k] !== (owns(f.counts,k)?f.counts[k]:0)))
    invalid('invalid_feed',503);
  return f;
}

function competitionPayload(v,preview) {
  checkKeys(v,['environment','schema_version','source','candidate_id','listing_url','revision',
    'category','approval_status','approved_at','fields','recovery_of'],'invalid_competition');
  if (v.environment!=='prod' || v.schema_version!=='1.0' || !COMP_SOURCES.includes(v.source)
      || !['Comp','Comp (Invite)','Tournament'].includes(v.category)
      || !validCompetitionIdentity(v.source,v.candidate_id,v.listing_url)
      || typeof v.revision!=='string' || !HEX.test(v.revision)) invalid('invalid_competition');
  if (preview) {
    if (v.approval_status!=='preview' || owns(v,'approved_at') || owns(v,'recovery_of'))
      invalid('preview_only');
  } else {
    if (v.approval_status!=='approved' || !validTimestamp(v.approved_at)
        || Date.parse(v.approved_at)>Date.now()+300000) invalid('explicit_approval_required');
    if (owns(v,'recovery_of') && (typeof v.recovery_of!=='string' || !HEX.test(v.recovery_of)))
      invalid('invalid_recovery_envelope');
  }
  checkKeys(v.fields,EDITABLE,'invalid_fields');
  const {event_name,city,state,event_date,instagram_link}=v.fields;
  if (!plain(event_name,512) || !plain(city,128) || /^(unknown|tbd)$/i.test(city.trim())
      || !STATES.includes(state) || !validDate(event_date)) invalid('invalid_competition_fields');
  // Organizer contact is optional for calendar discoveries. An explicit
  // approval of a possible match may publish without an Instagram profile.
  // Canonicalize omitted, null and empty values to the same delivery identity.
  const hasProfile=instagram_link!=null && instagram_link!=='';
  if (hasProfile && !validProfile(instagram_link)) invalid('invalid_organizer_profile');
  const event={candidate_id:v.candidate_id,source_url:v.listing_url,revision:v.revision,
    approval_status:v.approval_status,category:v.category,event_name:event_name.trim(),
    instagram_handle:hasProfile ? instagram_link.match(PROFILE)[1].toLowerCase() : null,city:city.trim(),state,
    event_date_text:event_date};
  if (preview) return event;
  event.approved_at=v.approved_at;
  return {schema_version:'2.0',source:v.source+'-via-muse',run_date:v.approved_at.slice(0,10),
    generated_at:v.approved_at,counts:{approved:1},events:[event],
    ...(owns(v,'recovery_of') ? {recovery_of:v.recovery_of} : {})};
}

async function checkCompetitionListing(event,env,source) {
  const feed=await competitionFeed(env,source);
  const item=feed.items.find(i=>i.candidate_id===event.candidate_id);
  if (!item || item.listing_url!==event.source_url || item.revision!==event.revision)
    invalid('review_latest_listing',409);
  if (!['candidate','possible'].includes(item.decision)) invalid('excluded_listing',409);
  if (event.city.toLowerCase()===item.fields.city.trim().toLowerCase()
    && event.state===item.fields.state && item.venue_coordinates)
    event.venue_coordinates=item.venue_coordinates;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const test = url.pathname === '/v2/muse/approved/test';
    const ping = url.pathname === '/v2/ping';
    const status = url.pathname === '/v2/muse/approved/status';
    const feedSource = url.pathname === COMP_ROOT+'feed' ? 'smoothcomp' :
      url.pathname === COMP_ROOT+'ibjjf/feed' ? 'ibjjf' : null;
    const feed = feedSource!==null;
    const validate = url.pathname === COMP_ROOT+'validate';
    const competition = url.pathname === COMP_ROOT+'approved';
    if (url.hostname !== HOST || !(feed || validate || competition || status || test || ping || url.pathname === '/v2/muse/approved') || (!status && url.search)) return response(404,{ok:false,error:'not_found'});
    if (request.method !== ((status || feed)?'GET':'POST')) return response(405,{ok:false,error:'method_not_allowed'});
    if (!/^[a-f0-9]{64}$/.test(env.MUSE_WEBHOOK_TOKEN || '') || !env.EVENTS_INBOX || typeof env.EVENTS_INBOX.put !== 'function') {
      return response(503,{ok:false,error:'not_configured'});
    }
    try {
      if (!await authorized(request, env.MUSE_WEBHOOK_TOKEN)) return response(401,{ok:false,error:'unauthorized'});
      if (feed) return response(200,await competitionFeed(env,feedSource));
      if (!feed && !validate && !status && !test && !ping && env.EVENTS_PROD_INTAKE_ENABLED !== 'true')
        invalid('production_intake_disabled',503);
      if (competition && (env.COMPETITION_PUBLICATION_ENABLED!=='true' ||
          env.EVENTS_AUTOMATION_ENABLED!=='true' || typeof env.EVENTS_TRIGGER_QUEUE?.send!=='function'))
        invalid('competition_publication_disabled',503);
      if (status) return await publicationStatus(url,env);
      if (ping) return response(200,{ok:true,environment:'prod',mode:'ping'});
      if (!/^application\/json(?:\s*;\s*charset\s*=\s*"?utf-8"?)?$/i.test((request.headers.get('Content-Type') || '').trim())) return response(415,{ok:false,error:'unsupported_media_type'});
      const input = await readBody(request);
      if (validate) {
        const event=competitionPayload(input,true);
        await checkCompetitionListing(event,env,input.source);
        return response(200,{ok:true,environment:'prod',mode:'validate',stage:'validated',
          candidate_id:event.candidate_id,stored:false,queued:false});
      }
      // PROD requires an explicit environment at the transport boundary.
      // Preserve the tested v2 normalized payload and delivery identity.
      let payload;
      if (competition) {
        payload=competitionPayload(input,false);
      } else {
        if (!object(input) || input.environment !== 'prod') invalid('invalid_environment');
        const {environment,...envelope}=input;
        payload=normalize(envelope);
        // Story rollout is independently disabled until explicitly enabled.
        // The nonpublishing test endpoint remains available; existing feed
        // and competition publication switches are unaffected.
        if (!test && payload.source===STORY_SOURCE &&
            (env.STORY_PUBLICATION_ENABLED!=='true' ||
             env.EVENTS_AUTOMATION_ENABLED!=='true' || typeof env.EVENTS_TRIGGER_QUEUE?.send!=='function'))
          invalid('story_publication_disabled',503);
      }
      // Ignore delivery timestamp when hashing. Never overwrite a previously accepted batch.
      const {generated_at,...identity} = payload;
      const hash = Array.from(new Uint8Array(await digest(JSON.stringify(identity))), b => b.toString(16).padStart(2,'0')).join('');
      if (payload.recovery_of === hash) invalid('invalid_recovery_envelope');
      const mode = test ? 'test' : 'approved';
      const key = (test ? 'test/approved/v2/' : 'approved/v2/') + hash + '.json';
      // Competition identity is computed before enrichment, so exact retries
      // survive a changed/stale feed after the initial durable acceptance.
      let accepted = false;
      if (competition) {
        const receipt = await statusRecord(env,'status/v2/'+hash+'.json');
        const cid=Array.from(new Uint8Array(await digest(payload.events[0].candidate_id)),
          b=>b.toString(16).padStart(2,'0')).join('');
        if (receipt && receipt.schema===1 && receipt.environment==='prod' &&
            receipt.delivery_id===hash && object(receipt.candidates) && owns(receipt.candidates,cid))
          return response(200,{ok:true,environment:'prod',mode,delivery_id:hash,approved:1,stage:'received',duplicate:true});
        const active=await statusRecord(env,key);
        if (active) {
          if (active.delivery_id!==hash || active.environment!=='prod' || active.mode!=='approved')
            throw Error('Invalid accepted competition');
          accepted=true;
        } else {
          await checkCompetitionListing(payload.events[0],env,input.source);
        }
      }
      const record = {
        inbox_schema_version:2, environment:'prod', mode, delivery_id:hash,
        received_at:new Date().toISOString(), payload
      };
      const stored = accepted ? null : await env.EVENTS_INBOX.put(key, JSON.stringify(record), {
        onlyIf:new Headers({'If-None-Match':'*'}),
        httpMetadata:{contentType:'application/json'}
      });
      const duplicate = stored === null;
      if (!test && env.EVENTS_AUTOMATION_ENABLED === 'true') {
        // Await the queue write rather than acknowledging before it succeeds.
        // Identical retries enqueue the same key again so a previously failed
        // queue write can recover. The consumer collapses duplicate keys and
        // ignores keys already archived; the Git ledger protects the CSV.
        // Any queue failure returns retryable 503, with the R2 object intact.
        if (!env.EVENTS_TRIGGER_QUEUE || typeof env.EVENTS_TRIGGER_QUEUE.send !== 'function') {
          throw new Error('Missing PROD events queue binding');
        }
        await env.EVENTS_TRIGGER_QUEUE.send({
          bucket:'anyjj-events-inbox-prod',
          action:'PutObject',
          object:{key}
        });
      }
      return response(duplicate ? 200 : 201,{ok:true,environment:'prod',mode,delivery_id:hash,approved:payload.events.length,stage:'received',duplicate});
    } catch(error) {
      if (error instanceof Invalid) return response(error.status,{ok:false,error:error.message});
      // Don't log raw submission, authentication headers, or exception fields.
      console.error('Muse intake failed');
      return response(503,{ok:false,error:'temporarily_unavailable'});
    }
  }
};
