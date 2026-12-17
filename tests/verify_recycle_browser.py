import sys
from pathlib import Path
from urllib.parse import urlparse,parse_qs
project=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(project/'tests'),str(project)]
import test_control as fixture
from playwright.sync_api import sync_playwright
root=project/'app'
with sync_playwright() as pw:
 browser=pw.chromium.launch(headless=True,executable_path='/usr/bin/chromium',args=['--no-sandbox'])
 for width in [1366,390]:
  f=fixture.ControlTests();f.setUp()
  f.client.post(f'/items/{f.pid}/delete',data={'store':'spinza'})
  context=browser.new_context(viewport={'width':width,'height':900});page=context.new_page()
  def handle(route):
   req=route.request;path=urlparse(req.url).path;query=urlparse(req.url).query
   if path.startswith('/static/') and (root/path.lstrip('/')).is_file():
    p=root/path.lstrip('/');route.fulfill(body=p.read_bytes(),content_type='text/css' if p.suffix=='.css' else 'application/javascript' if p.suffix=='.js' else 'application/octet-stream');return
   if path.startswith('/admin/cestino'):
    r=f.client.post(path,data={k:v[0] for k,v in parse_qs(req.post_data or '').items()},follow_redirects=False) if req.method=='POST' else f.client.get(path+('?' +query if query else ''))
    headers={k:v for k,v in r.headers.items() if k.lower() not in ['content-length','content-encoding','set-cookie']}
    route.fulfill(status=r.status_code,headers=headers,body=r.content);return
   route.fulfill(body='{}',content_type='application/json')
  context.route('**/*',handle);page.on('dialog',lambda d:d.accept())
  page.goto('https://testserver/admin/cestino');assert page.get_by_role('button',name='Ripristina',exact=True).is_visible()
  assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth'),width
  page.get_by_role('button',name='Ripristina',exact=True).click();page.wait_for_url('**/admin/cestino?restored=true')
  assert 'Ripristino completato' in page.inner_text('body')
  assert len(f.sql("SELECT * FROM products WHERE name='Cola'"))==2
  page.get_by_role('link',name='Già ripristinati',exact=True).click();assert 'Ripristinato da testadmin' in page.inner_text('body')
  print('Cestino: visualizzazione, ripristino e storico verificati',width,flush=True)
  context.close()
 browser.close()
