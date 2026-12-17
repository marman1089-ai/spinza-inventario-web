import sys,json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'tests'),str(root)]
import test_control as fixture
from playwright.sync_api import sync_playwright

f=fixture.ControlTests();f.setUp()
points=[('reburger_camaldoli',43.7687126,11.2412888),('reburger_maggio',43.7652894,11.2482198),('spinza',43.7673656,11.2460991)]
for store,lat,lon in points:f.sql('INSERT INTO closure_store_locations VALUES(?,?,?,?)',(store,lat,lon,'testadmin'))
f.login(2);html=f.client.get('/report-chiusura').text
with sync_playwright() as pw:
 browser=pw.chromium.launch(headless=True,executable_path='/usr/bin/chromium',args=['--no-sandbox'])
 for width in [1366,390]:
  context=browser.new_context(viewport={'width':width,'height':900})
  context.add_init_script("Object.defineProperty(navigator,'geolocation',{value:{getCurrentPosition(ok,fail){if(window.denyGPS)fail({code:1});else ok({coords:{latitude:43.7687126,longitude:11.2412888,accuracy:15}});}}});")
  page=context.new_page();page.set_default_timeout(6000);page.on('pageerror',lambda e: print('JS ERROR',str(e),flush=True));posts=[];dialogs=[];accept=[False]
  def handle(route):
   path=route.request.url.split('https://testserver',1)[-1].split('?')[0]
   if route.request.method=='POST':
    if path=='/report-chiusura/salva':posts.append(route.request.post_data);route.fulfill(body='SAVED')
    else:route.fulfill(body='{}',content_type='application/json')
    return
   if path=='/report-chiusura':route.fulfill(body=html,content_type='text/html');return
   if path.startswith('/static/') and (root/'app'/path.lstrip('/')).is_file():
    p=root/'app'/path.lstrip('/');route.fulfill(body=p.read_bytes(),content_type='application/javascript' if p.suffix=='.js' else 'text/css' if p.suffix=='.css' else 'application/octet-stream');return
   route.fulfill(body='')
  context.route('**/*',handle)
  def on_dialog(dialog):dialogs.append(dialog.message);dialog.accept() if accept[0] else dialog.dismiss()
  page.on('dialog',on_dialog)
  page.goto('https://testserver/report-chiusura');page.locator('[name=shift_start]').fill('10:00');page.locator('[name=shift_end]').fill('16:00');page.locator('[name=cash_fund_mode]').select_option('excluded')
  page.locator('#save-closing').click()
  assert dialogs and 'Camaldoli' in dialogs[-1] and 'Spinza' in dialogs[-1],dialogs
  assert not posts
  assert page.locator('#save-closing').is_enabled()
  page.evaluate('window.denyGPS=true')
  page.locator('#save-closing').click();assert 'Non è stato possibile' in dialogs[-1];assert not posts
  page.evaluate('window.denyGPS=false');accept[0]=True
  page.locator('#save-closing').click();
  try:page.wait_for_url('**/report-chiusura/salva',timeout=6000)
  except Exception:
   print('DEBUG',page.url,posts,dialogs,page.locator('#closing-form').evaluate('(f)=>Array.from(f.elements).filter(e=>e.validity&&!e.validity.valid).map(e=>[e.name,e.validationMessage])'),flush=True);raise
  assert len(posts)==1 and 'latitude' not in posts[0] and 'longitude' not in posts[0]
  print('GPS popup, annulla, permesso negato e invio singolo verificati',width)
  context.close()
 browser.close()
