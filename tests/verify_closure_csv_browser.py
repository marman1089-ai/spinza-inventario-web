import sys
from pathlib import Path
from urllib.parse import urlparse
project=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(project/'tests'),str(project)]
import test_control as fixture
from playwright.sync_api import sync_playwright
root=project/'app'
f=fixture.ControlTests();f.setUp();f.login(store='ALL')
html=f.client.get('/report-chiusura?store=ALL&month=2026-11').text
with sync_playwright() as pw:
 browser=pw.chromium.launch(headless=True,executable_path='/usr/bin/chromium',args=['--no-sandbox'])
 for width in [1366,390]:
  context=browser.new_context(viewport={'width':width,'height':900},accept_downloads=True);page=context.new_page()
  def handle(route):
   path=urlparse(route.request.url).path
   if path=='/report-chiusura':route.fulfill(body=html,content_type='text/html');return
   if path=='/report-chiusura/esporta.csv':
    r=f.client.get(path+'?'+urlparse(route.request.url).query);route.fulfill(status=r.status_code,headers=dict(r.headers),body=r.content);return
   if path.startswith('/static/') and (root/path.lstrip('/')).is_file():
    p=root/path.lstrip('/');route.fulfill(body=p.read_bytes(),content_type='text/css' if p.suffix=='.css' else 'application/javascript' if p.suffix=='.js' else 'application/octet-stream');return
   route.fulfill(body='{}',content_type='application/json')
  context.route('**/*',handle);page.goto('https://testserver/report-chiusura')
  page.get_by_text('Esporta report chiusura in CSV',exact=True).click()
  form=page.locator('[data-closure-csv]');assert form.locator('[data-csv-days]').is_visible();assert not form.locator('[data-csv-months]').is_visible()
  form.locator('[name=mode]').select_option('months');assert form.locator('[data-csv-months]').is_visible();assert not form.locator('[data-csv-days]').is_visible()
  form.locator('[name=first_month]').fill('2026-10');form.locator('[name=last_month]').fill('2026-11')
  with page.expect_download() as downloading:form.get_by_role('button',name='Scarica CSV').click()
  download=downloading.value;assert '2026-10-01-2026-11-30.csv' in download.suggested_filename
  assert Path(download.path()).read_bytes().startswith(b'\xef\xbb\xbf')
  # The period controls must fit on a phone even though the pre-existing all-store calendar scrolls horizontally.
  assert form.evaluate('(el)=>el.getBoundingClientRect().right<=window.innerWidth'),width
  print('Filtri giorni/mesi e download CSV verificati',width,flush=True)
  context.close()
 browser.close()
