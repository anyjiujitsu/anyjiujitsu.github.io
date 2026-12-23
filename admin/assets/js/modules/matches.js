import { CUSTOMIZATION } from '../../../../customization.js';
import { readActiveConfig, isR2Backend } from '../../../../opens/live-data.js?v=r2-1';

// The competition catalog is independent of any city or existing event page.
// Dispatch uses the same GitHub token entered in the admin header.
export async function initMatchesPreview(){
  const pick = document.getElementById('matchesPicker');
  if (!pick) return;
  const toggle = document.getElementById('matchesToggle');
  const menu = document.getElementById('matchesMenu');
  const options = document.getElementById('matchesOptions');
  const text = document.getElementById('matchesSelectionText');
  const count = document.getElementById('matchesCount');
  const filter = document.getElementById('matchesFilter');
  const button = document.getElementById('matchesGetCompetitions');
  const status = document.getElementById('matchesFetchStatus');
  const selected = new Set();
  const refreshRate = document.getElementById('matchesRefreshRate');
  const currentComps = document.getElementById('matchesCurrentComps');
  const currentRate = document.getElementById('matchesCurrentRate');
  const currentStatus = document.getElementById('matchesCurrentStatus');
  const pauseButton = document.getElementById('matchesPause');
  const resumeButton = document.getElementById('matchesResume');
  let currentConfig = {enabled:false,refresh_minutes:10,competitions:[]};
  let configLoaded = false;
  let competitions = [];
  const splashOptions = document.getElementById('splashOptions');
  const splashFilter = document.getElementById('splashFilter');
  const splashSave = document.getElementById('splashSave');
  const splashStatus = document.getElementById('splashSaveStatus');
  const splashSelected = new Set();
  function splashDate(comp){
    const iso = comp.brackets_release_date;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return 'Brackets date not announced';
    const date = new Date(`${iso}T12:00:00Z`);
    return Number.isNaN(date.getTime()) ? 'Brackets date not announced' : `Brackets: ${date.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'UTC'})}`;
  }
  function drawSplashOptions(){
    if(!splashOptions)return;
    splashOptions.replaceChildren();
    const query = splashFilter.value.trim().toLowerCase();
    const visible = competitions.filter(c => c.name.toLowerCase().includes(query))
      .sort((a,b) => Number(splashSelected.has(b.id))-Number(splashSelected.has(a.id)) ||
        String(a.brackets_release_date||'9999').localeCompare(String(b.brackets_release_date||'9999')) || a.name.localeCompare(b.name));
    if(!visible.length){splashOptions.textContent = 'No matching competitions in the catalog.';return;}
    for(const comp of visible){
      const label=document.createElement('label'); label.className='adminSplashChoice';
      const input=document.createElement('input');input.type='checkbox';input.checked=splashSelected.has(comp.id);
      input.addEventListener('change',()=>{if(input.checked)splashSelected.add(comp.id);else splashSelected.delete(comp.id);drawSplashOptions();});
      const content=document.createElement('span');content.textContent=comp.name;
      const date=document.createElement('small');date.textContent=splashDate(comp);content.append(date);
      label.append(input,content);splashOptions.append(label);
    }
  }
  splashFilter?.addEventListener('input',drawSplashOptions);
  async function loadSplash(){
    const response=await fetch(`../opens/splash.json?t=${Date.now()}`,{cache:'no-store'});
    if(!response.ok)throw new Error(`Splash settings unavailable: HTTP ${response.status}`);
    const settings=await response.json();
    splashSelected.clear();
    (settings.competition_ids||[]).forEach(id=>splashSelected.add(String(id)));
    document.querySelector(`input[name="splashState"][value="${settings.active?'active':'inactive'}"]`).checked=true;
    drawSplashOptions();
  }

  function drawCurrent(){
    currentComps.replaceChildren();
    const values = currentConfig.competitions || [];
    if (!values.length) currentComps.textContent = 'No competitions configured.';
    else for (const c of values){const item=document.createElement('div');item.textContent=c.name;currentComps.append(item);}
    currentRate.textContent = `${currentConfig.refresh_minutes} min`;
    currentStatus.textContent = currentConfig.competitions.length ? (currentConfig.enabled ? 'RUNNING' : 'PAUSED') : 'NO ACTIVE MATCHES';
    pauseButton.disabled = saving || !configLoaded || !currentConfig.competitions.length || !currentConfig.enabled;
    resumeButton.disabled = saving || !configLoaded || !currentConfig.competitions.length || currentConfig.enabled;
    saveButton.disabled = saving || !configLoaded;
  }

  const owner = CUSTOMIZATION.adminGitHubOwner;
  const repo = CUSTOMIZATION.adminGitHubRepo;
  const branch = CUSTOMIZATION.adminGitHubBranch || 'main';
  const workflow = 'ibjjf-competition-catalog.yml';
  const endpoint = `https://api.github.com/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
  const headers = token => ({'Accept':'application/vnd.github+json','Authorization':`Bearer ${token}`,'X-GitHub-Api-Version':'2022-11-28'});
  const saveStatus = document.getElementById('matchesSaveStatus');
  const saveButton = document.getElementById('matchesSave');
  async function loadConfig(){
    const config = await readActiveConfig();
    currentConfig = {
      enabled: Boolean(config.enabled),
      refresh_minutes: [5,10,15,20].includes(Number(config.refresh_minutes)) ? Number(config.refresh_minutes) : 10,
      competitions: Array.isArray(config.competitions) ? config.competitions : [],
      updated_at: config.updated_at || null
    };
    configLoaded = true;
    selected.clear();
    currentConfig.competitions.forEach(c => selected.add(String(c.id)));
    refreshRate.value = String(currentConfig.refresh_minutes);
    drawCurrent();
  }
  // Compare-and-swap using the latest GitHub SHA avoids overwriting unrelated changes.
  async function saveLegacyConfig(config){
    const token = await getToken();
    if (!token) throw new Error('Enter your GitHub token first.');
    const url = `${endpoint}/contents/opens/config.json`;
    const read = await fetch(`${url}?ref=${encodeURIComponent(branch)}`, {headers:headers(token),cache:'no-store'});
    if (!read.ok) throw new Error(`Cannot read config from GitHub: HTTP ${read.status}`);
    const file = await read.json();
    const payload = JSON.stringify({...config, updated_at:new Date().toISOString()},null,2)+'\n';
    const encoded = btoa(Array.from(new TextEncoder().encode(payload), b=>String.fromCharCode(b)).join(''));
    const response = await fetch(url,{method:'PUT',headers:{...headers(token),'Content-Type':'application/json'},body:JSON.stringify({message:'Update OPENS match monitoring',content:encoded,sha:file.sha,branch})});
    if(!response.ok)throw new Error(`Cannot save configuration: HTTP ${response.status} ${(await response.text()).slice(0,160)}`);
    currentConfig={...config,updated_at:JSON.parse(payload).updated_at};drawCurrent();
  }
  // R2 control changes use the very same serialized refresh workflow.
  // The browser never receives R2 write credentials.
  async function dispatchOperation(mode, candidate = null, force = false){
    const token = await getToken();
    if (!token) throw new Error('Enter your GitHub token first.');
    const id = crypto.randomUUID();
    const inputs = {mode, request_id:id, force:String(force)};
    if (candidate) {
      const payload = JSON.stringify(candidate);
      if (new TextEncoder().encode(payload).length > 45000) throw new Error('Too many selected competitions for one request.');
      inputs.candidate = btoa(Array.from(new TextEncoder().encode(payload), b=>String.fromCharCode(b)).join(''));
    }
    const response = await fetch(`${endpoint}/actions/workflows/opens-refresh.yml/dispatches`, {
      method:'POST', headers:{...headers(token),'Content-Type':'application/json'},
      body:JSON.stringify({ref:branch,inputs})
    });
    if (![200,204].includes(response.status)) throw new Error(`GitHub rejected the request (HTTP ${response.status}): ${(await response.text()).slice(0,180)}`);
    return {id,token};
  }
  async function awaitOutcome({id,token}, expected) {
    const expires = Date.now() + 15*60*1000;
    while(Date.now() < expires) {
      // A unique correlation ID prevents a scheduled/force run from being
      // mistaken for this admin request.
      try {
        const cfg = await readActiveConfig();
        if (cfg.request_id === id && expected(cfg)) {
          await loadConfig();
          return true;
        }
      } catch(error) { /* wait for published settings */ }
      try {
        const response = await fetch(`${endpoint}/actions/workflows/opens-refresh.yml/runs?event=workflow_dispatch&per_page=30`,{headers:headers(token),cache:'no-store'});
        if (response.ok) {
          const run = ((await response.json()).workflow_runs || []).find(r=>r.display_title===`OPENS ${id}` && r.head_branch===branch);
          if (run?.status === 'completed' && run.conclusion !== 'success') {
            throw new Error(`OPENS workflow ${run.conclusion}; check its log and reload active settings.`);
          }
          if (run?.status === 'completed' && run.conclusion === 'success') {
            saveStatus.textContent = await isR2Backend() ? 'Workflow complete — confirming live snapshot…' : 'Workflow complete — awaiting Pages publication…';
          }
        }
      } catch(error) {
        if (error.message.startsWith('OPENS workflow ')) throw error;
      }
      await new Promise(resolve=>setTimeout(resolve,7000));
    }
    configLoaded=false;
    saveStatus.textContent='Request still unconfirmed. Check GitHub Actions and reload CURRENT MATCHES; do not submit again until the outcome is known.';
    return false;
  }
  let saving = false;
  drawCurrent();
  async function saveMonitoringState(enabled){
    if(saving || !configLoaded || !currentConfig.competitions.length)return;
    saving=true;drawCurrent();
    saveStatus.textContent=enabled?'RESUMING — Waiting for the refresh workflow…':'PAUSING — Waiting for any running scrape to finish…';
    try {
      if (await isR2Backend()) {
        const operation = await dispatchOperation(enabled?'resume':'pause');
        if (!await awaitOutcome(operation,cfg=>cfg.enabled===enabled)) return;
      } else {
        await saveLegacyConfig({...currentConfig,enabled});
      }
      if (!enabled) {
        saveStatus.textContent='PAUSED — Existing matches remain published. Future scheduled scrapes are skipped.';
      } else {
        try {
          await dispatchOperation('refresh',null,true);
          saveStatus.textContent='RUNNING — Monitoring resumed; an immediate scrape was requested.';
        } catch(error) {
          saveStatus.textContent=`RUNNING — Monitoring resumed, but the immediate scrape could not start (${error.message}). Scheduled checks remain enabled.`;
        }
      }
    } catch(error) {
      saveStatus.textContent=`Unable to confirm monitoring change: ${error.message}`;
      try { await loadConfig(); } catch (_) {}
    } finally {saving=false;drawCurrent();}
  }
  pauseButton.addEventListener('click',()=>saveMonitoringState(false));
  resumeButton.addEventListener('click',()=>saveMonitoringState(true));
  saveButton.addEventListener('click',async()=>{
    const configured=[...selected].map(id=>competitions.find(c=>String(c.id)===id)||currentConfig.competitions.find(c=>String(c.id)===id)).filter(Boolean);
    if(!configured.length){saveStatus.textContent='Select at least one competition before saving.';return;}
    if(configured.length!==selected.size){saveStatus.textContent='One or more selections are missing from the catalog.';return;}
    if(configured.some(c=>!/^\d+$/.test(String(c.id)))){saveStatus.textContent='Competition IDs must be verified numeric IDs.';return;}
    const rate=Number(refreshRate.value);
    if(![5,10,15,20].includes(rate)){saveStatus.textContent='Select a valid refresh rate.';return;}
    if(saving || !configLoaded)return;
    saving=true;drawCurrent();
    saveStatus.textContent='CHECKING — Verifying the new competitions before changing CURRENT MATCHES…';
    try{
      const candidate={enabled:true,refresh_minutes:rate,competitions:configured};
      const operation = await dispatchOperation('refresh',candidate,true);
      if (await awaitOutcome(operation,cfg=>cfg.enabled && Number(cfg.refresh_minutes)===rate &&
          cfg.competitions.length>0 && cfg.competitions.every(c=>configured.some(e=>String(e.id)===String(c.id))))) {
        saveStatus.textContent=currentConfig.competitions.length===configured.length
          ? 'ACTIVE — New matches published; scheduled monitoring is running.'
          : 'ACTIVE — Available competitions published; unsuccessful selections excluded. Scheduled monitoring is running.';
      }
    }catch(error){saveStatus.textContent=`Unable to confirm new matches: ${error.message}`;try{await loadConfig();}catch(_){}}
    finally{saving=false;drawCurrent();}
  });
  function update(){
    text.textContent = selected.size ? `${selected.size} COMPETITION${selected.size===1?'':'S'} SELECTED` : 'Select competitions…';
    count.textContent = `${selected.size} selected · ${competitions.length} available`;
  }
  function draw(){
    options.replaceChildren();
    const q = filter.value.toLocaleLowerCase().trim();
    const entries = competitions.filter(c => c.name.toLocaleLowerCase().includes(q));
    if (!entries.length){options.textContent = 'No matching competitions.';return;}
    for (const comp of entries){
      const row = document.createElement('label');row.className='adminMatchesOption';
      const cb = document.createElement('input');cb.type='checkbox';cb.checked=selected.has(comp.id);
      cb.addEventListener('change',()=>{cb.checked?selected.add(comp.id):selected.delete(comp.id);update();});
      const title = document.createElement('span');title.textContent=comp.name;
      row.append(cb,title);options.append(row);
    }
  }
  // Float outside the horizontally scrolling pager to avoid clipped options.
  // Phones use a viewport-bounded selection sheet with a scrollable list.
  document.body.append(menu);
  const mobileMenu = window.matchMedia('(max-width: 760px)');
  const backdrop = document.createElement('div');
  backdrop.className = 'adminMatchesBackdrop';
  backdrop.hidden = true;
  document.body.append(backdrop);
  const closeButton = document.createElement('button');
  closeButton.type = 'button';
  closeButton.className = 'adminMatchesMobileClose';
  closeButton.textContent = 'DONE';
  closeButton.setAttribute('aria-label', 'Close competitions');
  menu.prepend(closeButton);
  const visualViewport = window.visualViewport;
  function placeMenu(){
    if(menu.hidden) return;
    menu.style.position = 'fixed';
    menu.style.zIndex = '10001';
    menu.style.display = 'flex';
    menu.style.flexDirection = 'column';
    menu.style.boxSizing = 'border-box';
    options.style.minHeight = '0';
    options.style.flex = '1 1 auto';
    options.style.maxHeight = 'none';
    options.style.overflowY = 'auto';
    if(mobileMenu.matches){
      // visualViewport tracks the usable screen after the iOS keyboard appears.
      const top = visualViewport ? visualViewport.offsetTop : 0;
      const height = visualViewport ? visualViewport.height : window.innerHeight;
      const width = visualViewport ? visualViewport.width : window.innerWidth;
      const left = visualViewport ? visualViewport.offsetLeft : 0;
      const margin = 12;
      menu.style.top = `${top + margin}px`;
      menu.style.bottom = 'auto';
      menu.style.left = `${left + margin}px`;
      menu.style.right = 'auto';
      menu.style.width = `${Math.max(200,width - 2 * margin)}px`;
      menu.style.maxHeight = `${Math.max(150,height - 2 * margin)}px`;
      backdrop.hidden = false;
    } else {
      backdrop.hidden = true;
      const rect = toggle.getBoundingClientRect();
      const margin = 12;
      const viewportHeight = window.innerHeight;
      const viewportWidth = window.innerWidth;
      const below = viewportHeight - rect.bottom - margin - 6;
      const above = rect.top - margin - 6;
      const useAbove = below < 275 && above > below;
      const available = Math.max(130, useAbove ? above : below);
      const width = Math.min(Math.max(rect.width,290), viewportWidth - margin * 2);
      menu.style.width = `${width}px`;
      menu.style.left = `${Math.min(Math.max(margin,rect.left), viewportWidth - width - margin)}px`;
      menu.style.right = 'auto';
      menu.style.top = useAbove ? 'auto' : `${rect.bottom + 6}px`;
      menu.style.bottom = useAbove ? `${viewportHeight - rect.top + 6}px` : 'auto';
      menu.style.maxHeight = `${available}px`;
    }
  }
  function close(){
    menu.hidden = true;
    menu.style.display = '';
    backdrop.hidden = true;
    toggle.setAttribute('aria-expanded','false');
  }
  function open(){
    menu.hidden = false;
    toggle.setAttribute('aria-expanded','true');
    placeMenu();
    // On phones, do not automatically summon the keyboard.
    if(!mobileMenu.matches)filter.focus();
  }
  toggle.addEventListener('click',()=>menu.hidden ? open() : close());
  closeButton.addEventListener('click',close);
  backdrop.addEventListener('click',close);
  document.addEventListener('pointerdown',e=>{if(!pick.contains(e.target) && !menu.contains(e.target) && !backdrop.contains(e.target))close();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape')close();});
  window.addEventListener('resize',placeMenu);
  visualViewport?.addEventListener('resize',placeMenu);
  visualViewport?.addEventListener('scroll',placeMenu);
  mobileMenu.addEventListener('change',placeMenu);
  // Desktop floating menus close on scroll. Mobile sheets remain open while
  // their own competition list scrolls and while iOS adjusts for the keyboard.
  window.addEventListener('scroll',()=>{if(!mobileMenu.matches)close();},{passive:true});
  document.getElementById('adminPager')?.addEventListener('scroll',()=>{if(!mobileMenu.matches)close();},{passive:true});
  filter.addEventListener('input',draw);
  document.getElementById('matchesClearSelections').addEventListener('click',()=>{selected.clear();update();draw();});
  async function loadCatalog(){
    const res = await fetch(`./matches-competitions.json?t=${Date.now()}`,{cache:'no-store'});
    if (!res.ok) throw new Error(`Competition catalog unavailable (HTTP ${res.status})`);
    const data = await res.json();
    if(!Array.isArray(data.competitions))throw new Error('Invalid competition catalog');
    competitions = data.competitions.filter(c=>c.id && c.name).map(c=>({id:String(c.id),name:String(c.name),brackets_release_date:String(c.brackets_release_date||''),url:String(c.url||'')}));
    drawSplashOptions();
    const valid = new Set(competitions.map(c=>c.id));
    // Keep selected configured IDs even if the catalog has not been refreshed.
    draw();update();
    return data;
  }
  async function getToken(){
    const input = document.getElementById('ghToken');
    const raw = input?.value?.trim();
    if(raw)return raw;
    const explicit = CUSTOMIZATION.adminTokenStorageKey;
    const fallbackKey = `admin_github_token_${String(owner).toLowerCase().replace(/[^a-z0-9]+/g,'_')}_${String(repo).toLowerCase().replace(/[^a-z0-9]+/g,'_')}`;
    return localStorage.getItem(explicit || fallbackKey) || localStorage.getItem('anyjj_admin_github_token') || '';
  }
  splashSave?.addEventListener('click',async()=>{
    splashSave.disabled=true;splashStatus.textContent='Saving splash settings…';
    try {
      const token=await getToken();if(!token)throw new Error('Enter your GitHub token first.');
      const active=document.querySelector('input[name="splashState"]:checked')?.value==='active';
      const url=`${endpoint}/contents/opens/splash.json`;
      const read=await fetch(`${url}?ref=${encodeURIComponent(branch)}`,{headers:headers(token),cache:'no-store'});
      if(!read.ok && read.status!==404)throw new Error(`Cannot read splash settings: HTTP ${read.status}`);
      const sha=read.ok?(await read.json()).sha:null;
      const payload=JSON.stringify({active,competition_ids:[...splashSelected],updated_at:new Date().toISOString()},null,2)+'\n';
      const encoded=btoa(Array.from(new TextEncoder().encode(payload),b=>String.fromCharCode(b)).join(''));
      const body={message:'Update tracking splash settings',content:encoded,branch};if(sha)body.sha=sha;
      const response=await fetch(url,{method:'PUT',headers:{...headers(token),'Content-Type':'application/json'},body:JSON.stringify(body)});
      if(!response.ok)throw new Error(`Save failed: HTTP ${response.status} ${(await response.text()).slice(0,150)}`);
      splashStatus.textContent=active && currentConfig.enabled?'Saved. WARNING: scraper is RUNNING; public notice may conflict with live tracking.':'Saved. Changes appear after GitHub Pages publishes.';
    }catch(error){splashStatus.textContent=error.message;}
    finally{splashSave.disabled=false;}
  });
  try{await loadSplash();}catch(err){splashStatus.textContent=`Unable to load splash settings: ${err.message}`;}
  try { await loadConfig(); } catch (err) { configLoaded=false; drawCurrent(); saveStatus.textContent = `Unable to read active config: ${err.message}. Reload before changing live tracking.`; }
  let active = false;
  let pollTimer = null;
  let priorStamp = null;
  async function waitForCatalog(){
    let attempt = 0;
    clearInterval(pollTimer);
    pollTimer = setInterval(async()=>{
      if (++attempt > 24){ clearInterval(pollTimer); pollTimer=null; status.textContent='Catalog refresh is taking longer than expected. Check GitHub Actions and click RELOAD LIST.'; return; }
      try {
        const response = await fetch(`./matches-competitions.json?t=${Date.now()}`, {cache:'no-store'});
        if (!response.ok) return;
        const data = await response.json();
        if (!Array.isArray(data.competitions) || !data.competitions.length || data.updated_at === priorStamp) return;
        clearInterval(pollTimer); pollTimer=null;
        await loadCatalog();
        status.textContent=`${competitions.length} competitions loaded from IBJJF.`;
        button.textContent='REFRESH COMPS'; delete button.dataset.reload;
      } catch(error) { /* Keep polling while the publish/deployment completes. */ }
    }, 15000);
  }
  button.addEventListener('click',async()=>{
    if(active)return;
    if(button.dataset.reload==='true'){
      try{const data=await loadCatalog();status.textContent=competitions.length?`${competitions.length} competitions loaded.`:'Catalog is still empty; check GitHub Actions logs.';if(competitions.length && data.updated_at !== priorStamp){button.textContent='REFRESH COMPS';delete button.dataset.reload;clearInterval(pollTimer);}}
      catch(err){status.textContent='Not published yet. Check GitHub Actions; then try RELOAD LIST.';}
      return;
    }
    const token = await getToken();
    if(!token){status.textContent='Enter and save your GitHub token in the admin header first.';return;}
    active=true;button.disabled=true;
    status.textContent='Requesting IBJJF catalog refresh from GitHub Actions…';
    try{
      const previousResponse=await fetch(`./matches-competitions.json?t=${Date.now()}`,{cache:'no-store'});
      priorStamp=previousResponse.ok ? (await previousResponse.json()).updated_at || null : null;
      const response = await fetch(`${endpoint}/actions/workflows/${workflow}/dispatches`,{
        method:'POST',headers:{...headers(token),'Content-Type':'application/json'},body:JSON.stringify({ref:branch})
      });
      if(response.status!==204){
        const message = await response.text();
        throw new Error(`GitHub rejected refresh (HTTP ${response.status}): ${message.slice(0,180)}`);
      }
      status.textContent='GitHub refresh started. Waiting for the updated IBJJF catalog to publish…';
      button.textContent='RELOAD LIST'; button.dataset.reload='true';
      await waitForCatalog();
    }catch(err){status.textContent=err.message;}
    finally{active=false;button.disabled=false;}
  });
  try{
    const data=await loadCatalog();
    status.textContent = competitions.length ? `${competitions.length} IBJJF competitions loaded${data.updated_at ? ' · updated '+new Date(data.updated_at).toLocaleString() : ''}.` : 'No catalog loaded yet. Click REFRESH COMPS.';
  }catch(err){status.textContent='Catalog not loaded yet. Click REFRESH COMPS.';options.textContent='No catalog yet.';}
  drawCurrent();
}
