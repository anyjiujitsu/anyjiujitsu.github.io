"""Optional offline Chromium integration test (requires Playwright and Chromium)."""
import copy
import hashlib
import json
import os
import threading
from functools import partial
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT=Path(__file__).resolve().parents[1]
BASE='https://mock-opens.test'
source=json.loads((ROOT/'opens/athletes.json').read_text())
row=copy.deepcopy(source['athletes'][0]); row['result']=''; row['placement']=None
cid=str(row['competition_id'])
comp=next(c for c in source['published_competitions'] if str(c['id'])==cid)
snapshot={'athletes':[row], 'published_competitions':[comp], 'loaded_competition_ids':[cid], 'errors':{}, 'updated_at':'test'}
config={'enabled':True,'refresh_minutes':5,'competitions':[comp],'updated_at':'test'}
state={'bad':False,'key':'','rosters':{},'downloads':0,'operations':[]}
def update_roster():
    data=json.dumps(snapshot)
    key='rosters/'+hashlib.sha256(data.encode()).hexdigest()+'.json'
    state['key']=key; state['rosters'][key]=data
update_roster()

class Quiet(SimpleHTTPRequestHandler):
    def log_message(self,*args): pass

httpd=ThreadingHTTPServer(('127.0.0.1',0),partial(Quiet,directory=str(ROOT)))
threading.Thread(target=httpd.serve_forever,daemon=True).start()
host=f'http://127.0.0.1:{httpd.server_port}'

def mock_live(route):
    headers={'Access-Control-Allow-Origin':'*','Cache-Control':'no-store'}
    key=route.request.url.removeprefix(BASE+'/')
    if state['bad']:
        route.fulfill(status=503,headers=headers);return
    if key=='manifest.json':
        route.fulfill(json={'schema':1,'roster_key':state['key'],'config':config,'refresh_state':{},'published_at':'test'},headers=headers)
    elif key in state['rosters']:
        state['downloads']+=1
        route.fulfill(body=state['rosters'][key],content_type='application/json',headers=headers)
    else: route.fulfill(status=404,headers=headers)

def mock_github(route):
    if route.request.method=='POST' and route.request.url.endswith('/dispatches'):
        body=route.request.post_data_json; inputs=body['inputs']
        state['operations'].append(inputs)
        if inputs['mode'] in ('pause','resume'):
            config.update(enabled=inputs['mode']=='resume',request_id=inputs['request_id'])
        route.fulfill(status=204,headers={'Access-Control-Allow-Origin':'*'})
    elif route.request.method=='OPTIONS':
        route.fulfill(status=204,headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*','Access-Control-Allow-Methods':'GET,POST,OPTIONS'})
    else:route.fulfill(json={'workflow_runs':[]},headers={'Access-Control-Allow-Origin':'*'})

with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'),args=['--no-sandbox'])
    context=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
    context.route('**/opens/live-data.json',lambda r:r.fulfill(json={'url':BASE}))
    context.route(BASE+'/**',mock_live)
    context.route('https://api.github.com/**',mock_github)
    context.add_init_script("""const orig=window.setInterval; window.setInterval=(fn,ms,...args)=>orig(fn,ms===30000?300:ms,...args);""")
    page=context.new_page()
    errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
    page.goto(host+'/')
    page.locator('#tabComps').click()
    expect(page.locator('#bostonStatus')).to_contain_text('Select a competition',timeout=10000)
    page.locator('#competitionToggle').click()
    page.locator('#competitionOptions input').first.check()
    page.locator('#academyToggle').click()
    page.locator('#academyOptions input').first.check()
    expect(page.locator('.boston-match-card--active')).to_be_visible()
    downloads=state['downloads']
    page.wait_for_timeout(1000)
    assert state['downloads']==downloads,'unchanged roster was downloaded again'
    # The live dataset flips without page reload or filter change.
    row['result']='WIN';update_roster()
    expect(page.locator('.boston-match-card--finished')).to_be_visible(timeout=10000)
    expect(page.locator('.boston-match-card--active')).to_have_count(0)
    assert page.locator('#academyLabel').inner_text().endswith('1')
    state['bad']=True
    expect(page.locator('#bostonStatus')).to_contain_text('temporarily unavailable')
    expect(page.locator('.boston-match-card--finished')).to_be_visible()
    state['bad']=False
    expect(page.locator('#bostonStatus')).not_to_contain_text('temporarily unavailable')
    # Admin uses the live manifest and dispatches controls, not direct writes.
    admin=context.new_page();admin.on('pageerror',lambda e:errors.append(str(e)))
    admin.goto(host+'/admin/')
    admin.locator('#ghToken').fill('fake-token')
    admin.locator('[data-view="matches"]').click()
    expect(admin.locator('#matchesCurrentStatus')).to_have_text('RUNNING')
    admin.locator('#matchesPause').click()
    expect(admin.locator('#matchesCurrentStatus')).to_have_text('PAUSED')
    admin.locator('#matchesResume').click()
    expect(admin.locator('#matchesCurrentStatus')).to_have_text('RUNNING')
    expect(admin.locator('#matchesSaveStatus')).to_contain_text('immediate scrape was requested')
    assert [o['mode'] for o in state['operations']]==['pause','resume','refresh']
    assert not errors, errors
    print('PASS: mobile embedded COMPS, no repeat roster download, live ACTIVE→FINISHED transition, outage recovery, admin PAUSE/RESUME.')
    browser.close()
httpd.shutdown()
