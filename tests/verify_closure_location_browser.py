import sys,json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'tests'),str(root)]
import test_control as fixture
from playwright.sync_api import sync_playwright

f=fixture.ControlTests();f.setUp()
points=[('reburger_camaldoli',43.7687126,11.2412888),('reburger_maggio',43.7652894,11.2482198),('spinza',43.7673656,11.2460991)]
for store,lat,lon in points:f.sql('INSERT INTO closure_store_locations VALUES(?,?,?,?)',(store,lat,lon,'testadmin'))
f.sql("INSERT INTO user_store_access(user_id,store) VALUES(2,'spinza')")
f.sql("INSERT INTO user_store_access(user_id,store) VALUES(2,'reburger_camaldoli')")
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
  def prepare():
   page.goto('https://testserver/report-chiusura');page.locator('[name=shift_start]').fill('10:00');page.locator('[name=shift_end]').fill('16:00');page.locator('[name=cash_fund_mode]').select_option('excluded')
   page.locator('[name=amount]').first.fill('123,45')
  prepare()
  page.locator('#save-closing').click()
  dialog=page.locator('dialog.closing-location-dialog');dialog.wait_for()
  assert 'Camaldoli' in dialog.inner_text() and 'Spinza' in dialog.inner_text()
  dialog.get_by_role('button',name='Annulla',exact=True).click()
  assert not posts and page.locator('#save-closing').is_enabled()
  assert page.locator('[name=amount]').first.input_value()=='123,45'
  page.evaluate('window.denyGPS=true');page.locator('#save-closing').click();dialog.wait_for()
  assert 'Non è stato possibile' in dialog.inner_text()
  dialog.get_by_role('button',name='Annulla',exact=True).click();assert not posts
  page.evaluate('window.denyGPS=false');page.locator('#save-closing').click();dialog.wait_for()
  dialog.get_by_role('button',name="Conferma Spinza Santa'Agostino",exact=True).click()
  page.wait_for_url('**/report-chiusura/salva',timeout=6000)
  assert len(posts)==1 and 'store=spinza' in posts[0]
  prepare();page.locator('#save-closing').click();dialog.wait_for()
  dialog.get_by_role('button',name='Usa Reburger Camaldoli',exact=True).click()
  page.wait_for_url('**/report-chiusura/salva',timeout=6000)
  assert len(posts)==2 and 'store=reburger_camaldoli' in posts[1] and 'location_switch_from=spinza' in posts[1]
  assert '123%2C45' in posts[1] and 'latitude' not in posts[1] and 'longitude' not in posts[1]
  print('GPS popup: annulla, conferma, cambio negozio con importi conservati e permesso negato verificati',width)
  context.close()
 browser.close()
