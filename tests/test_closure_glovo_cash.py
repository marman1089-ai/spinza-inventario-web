import json,unittest,csv,io
from bs4 import BeautifulSoup
import test_control as fixture


class GlovoCashTests(unittest.TestCase):
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def setUp(self):
        fixture.ControlTests.setUp(self)
        page=BeautifulSoup(self.client.get('/report-chiusura').text,'html.parser')
        token=page.select_one('[name=csrf]')['value']
        response=self.client.post('/report-chiusura/canali',data={'csrf':token,'store':'spinza','name':'Glovo'},follow_redirects=False)
        self.assertEqual(response.status_code,303)
    def payload(self,letter='a',cash='50',glovo='200',quota='20',pos='100',start='11:00',end='15:00',included=False):
        page=BeautifulSoup(self.client.get('/report-chiusura').text,'html.parser')
        data=dict(csrf=page.select_one('[name=csrf]')['value'],store='spinza',submission=letter*43,closure_date=self.dt,
            shift_required='1',shift_start=start,shift_end=end,cumulative_mode='1',cash_fund_mode='excluded',cash_fund_initial='0',
            channel=['POS','Cash','Glovo'],amount=[pos,cash,glovo],glovo_cash=quota)
        if included:data['glovo_cash_in_cash']='1'
        return data
    def save(self,**kwargs):
        data=self.payload(**kwargs)
        response=self.client.post('/report-chiusura/salva',data=data,follow_redirects=False)
        self.assertEqual(response.status_code,303,response.text)
        return data
    def test_move_cash_two_cumulative_shifts_export_and_retry(self):
        self.save()
        data=self.save(letter='b',cash='150',glovo='500',quota='50',pos='300',start='18:00',end='22:00')
        self.assertEqual(self.client.post('/report-chiusura/salva',data=data,follow_redirects=False).status_code,303)
        rows=self.sql('SELECT * FROM closure_reports ORDER BY id')
        self.assertEqual([r['total_cents'] for r in rows],[35000,60000])
        lines=[json.loads(r['lines_json']) for r in rows]
        self.assertEqual([{r['name']:r['cents'] for r in turn} for turn in lines],[{'POS':10000,'Cash':7000,'Glovo':18000},{'POS':20000,'Cash':13000,'Glovo':27000}])
        self.assertEqual([next(r['glovo_cash_cents'] for r in turn if r['name']=='Glovo') for turn in lines],[2000,3000])
        self.assertEqual(round(self.sql('SELECT SUM(amount) AS total FROM cash_entries')[0]['total']*100),95000)
        export=self.client.get('/report-chiusura/esporta.csv',params={'start':self.dt,'end':self.dt,'store':'spinza'})
        records=list(csv.DictReader(io.StringIO(export.content.decode('utf-8-sig')),delimiter=';'))
        self.assertEqual([r['Glovo in contanti (EUR)'] for r in records],['20,00','30,00'])
        self.assertEqual([r['Totale Glovo prima dello scorporo (EUR)'] for r in records],['200,00','300,00'])
    def test_cash_already_contains_share_is_not_added_twice(self):
        self.save(cash='70',included=True)
        row=self.sql('SELECT * FROM closure_reports')[0]
        self.assertEqual(row['total_cents'],35000)
        self.assertEqual({r['name']:r['cents'] for r in json.loads(row['lines_json'])},{'POS':10000,'Cash':7000,'Glovo':18000})
    def test_invalid_quota_and_decreasing_cumulative_roll_back(self):
        for quota in ['201','-1']:
            response=self.client.post('/report-chiusura/salva',data=self.payload(quota=quota),follow_redirects=False)
            self.assertEqual(response.status_code,422)
        self.assertEqual(self.sql('SELECT * FROM cash_entries'),[])
        self.save()
        data=self.payload(letter='c',cash='150',glovo='500',quota='10',pos='300',start='18:00',end='22:00')
        self.assertEqual(self.client.post('/report-chiusura/salva',data=data,follow_redirects=False).status_code,422)
        self.assertEqual(len(self.sql('SELECT * FROM closure_reports')),1)
    def test_admin_review_restores_raw_inputs_without_double_split(self):
        self.login(2);self.save();report=self.sql('SELECT id FROM closure_reports')[0]['id'];self.login()
        page=BeautifulSoup(self.client.get('/admin/file-da-verificare',params={'report_id':report}).text,'html.parser')
        self.assertEqual(page.select_one('[data-channel=Cash]')['value'],'50,00')
        self.assertEqual(page.select_one('[data-channel=Glovo]')['value'],'200,00')
        self.assertEqual(page.select_one('[name=glovo_cash]')['value'],'20,00')
        data=self.payload();data.update(csrf=page.select_one('#closing-form [name=csrf]')['value'],report_id=str(report))
        self.assertEqual(self.client.post('/admin/file-da-verificare/conferma',data=data,follow_redirects=False).status_code,303)
        self.assertEqual(round(self.sql('SELECT SUM(amount) AS total FROM cash_entries')[0]['total']*100),35000)
