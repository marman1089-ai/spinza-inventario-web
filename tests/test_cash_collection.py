import json,re,unittest
from datetime import date
from unittest.mock import patch
import test_control as fixture
from app.cash_collection import collection_windows,CollectionIndex
from app.cash_treasury import ensure_schema
from app.reconciliation import comparisons


def report(day,value,store='spinza',expenses=()):
    return dict(store=store,closure_date=day,created_by='dipendente',lines_json=json.dumps([dict(name='Cash',cents=value),dict(name='POS',cents=5000)]),expenses_json=json.dumps(list(expenses)))
def receipt(day,value,store='spinza'):
    return dict(store=store,day=day,amount_cents=value,counted_by='admin')

class CashCollectionTests(unittest.TestCase):
    def test_skipped_counts_accumulate_net_cash_and_keep_previous_day_rule(self):
        reports=[report('2026-11-19',10000),report('2026-11-20',15000),report('2026-11-21',20000,expenses=[dict(cents=1000,mode='included'),dict(cents=500,mode='cash_fund')])]
        counts=[receipt('2026-11-20',10000),receipt('2026-11-22',34000)]
        windows=collection_windows(reports,counts)
        row=windows['spinza','2026-11-22']
        self.assertEqual((row['report_start'],row['report_end']),('2026-11-20','2026-11-21'))
        self.assertEqual((row['declared'],row['difference'],row['report_days']),(34000,0,2))
        self.assertEqual(sum(r['declared'] for r in windows.values()),44000)
        self.assertEqual(CollectionIndex(windows).for_report('spinza','2026-11-20')['day'],'2026-11-22')
    def test_month_boundary_store_independence_and_real_zero(self):
        reports=[report('2026-10-30',1000),report('2026-10-31',2000),report('2026-11-01',3000),report('2026-10-31',4000,'reburger_maggio'),report('2026-11-01',5000,'reburger_maggio')]
        counts=[receipt('2026-10-31',1000),receipt('2026-11-01',0),receipt('2026-11-02',3000),receipt('2026-11-02',9000,'reburger_maggio')]
        w=collection_windows(reports,counts)
        self.assertEqual(w['spinza','2026-11-01']['difference'],-2000)
        self.assertEqual(w['spinza','2026-11-02']['declared'],3000)
        self.assertEqual(w['reburger_maggio','2026-11-02']['declared'],9000)
        self.assertEqual(w['reburger_maggio','2026-11-02']['report_start'],'2026-10-31')
    def test_missing_reports_are_not_invented_as_zero_and_multiple_shifts_sum(self):
        reports=[report('2026-11-20',1000),report('2026-11-20',2000),report('2026-11-22',4000)]
        w=collection_windows(reports,[receipt('2026-11-23',7000)])['spinza','2026-11-23']
        self.assertEqual(w['declared'],7000)
        self.assertEqual(w['missing_days'],1)
        self.assertIsNone(w['difference'])
        empty=collection_windows([], [receipt('2026-11-23',0)])['spinza','2026-11-23']
        self.assertIsNone(empty['declared'])
    def test_backdated_insertion_or_deletion_repartitions_expectation_not_actual_cash(self):
        reports=[report('2026-11-20',1000),report('2026-11-21',2000)]
        counts=[receipt('2026-11-22',3000)]
        self.assertEqual(collection_windows(reports,counts)['spinza','2026-11-22']['declared'],3000)
        split=collection_windows(reports,[receipt('2026-11-21',1000),*counts])
        self.assertEqual(split['spinza','2026-11-22']['declared'],2000)
        self.assertEqual(split['spinza','2026-11-22']['amount_cents'],3000)
        self.assertEqual(split['spinza','2026-11-22']['difference'],1000)
    def test_reconciliation_reuses_the_same_cumulative_cash_window(self):
        reports=[report('2026-11-20',1000),report('2026-11-21',2000)]
        rows=comparisons(reports,[],[receipt('2026-11-22',3000)])
        for r in rows:
            self.assertEqual(r['expected'],3000)
            self.assertEqual(r['cash_difference'],0)
            self.assertEqual(r['collection_day'],'2026-11-22')

class CashCollectionPageTests(unittest.TestCase):
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def setUp(self):
        fixture.ControlTests.setUp(self)
        from app import db
        with db.connect() as c:ensure_schema(c.cursor())
    def add_report(self,day,value,store='spinza'):
        r=report(day,value,store)
        return self.sql('INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)',(store,day,r['lines_json'],value+5000,'','testadmin',day,store+day))
    def add_count(self,day,value,store='spinza'):
        self.sql('INSERT INTO cash_store_receipts(store,day,amount_cents,counted_by) VALUES(?,?,?,?)',(store,day,value,'testadmin'))
    def test_preview_and_history_cross_month_no_virtual_receipts_saved(self):
        self.add_report('2026-10-30',1000);self.add_report('2026-10-31',2000);self.add_report('2026-11-01',3000)
        self.add_count('2026-10-31',1000)
        page=self.client.get('/contanti-nei-negozi/incassi?day=2026-11-02')
        self.assertEqual(page.status_code,200)
        self.assertIn('50,00 €',page.text)
        self.assertIn('Report dal 2026-10-31 al 2026-11-01',page.text)
        self.assertEqual(len(self.sql('SELECT * FROM cash_store_receipts')),1)
        csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        response=self.client.post('/contanti-nei-negozi/incassi',data={'csrf':csrf,'day':'2026-11-02','spinza':'50','reburger_maggio':''},follow_redirects=False)
        self.assertEqual(response.status_code,303)
        page=self.client.get(response.headers['location'])
        self.assertIn('Conforme',page.text)
        self.assertEqual(len(self.sql('SELECT * FROM cash_store_receipts')),2)
    def test_filtered_comparison_can_find_a_later_count_covering_the_report(self):
        self.add_report('2026-11-20',1000);self.add_report('2026-11-21',2000);self.add_count('2026-11-22',3000)
        page=self.client.get('/gestionale/controllo-dati?start=2026-11-20&end=2026-11-20')
        self.assertEqual(page.status_code,200)
        self.assertIn('Conteggio 2026-11-22',page.text)
        self.assertIn('report dal 2026-11-20 al 2026-11-21',page.text)
        self.assertIn('Apri il totale del conteggio',page.text)

class CollectionBoundaryTests(unittest.TestCase):
    def test_corrected_start_preserves_history_and_resumes_after_next_count(self):
        reports=[report('2026-12-21',3650),report('2026-12-22',4800),report('2026-12-24',18180),report('2026-12-25',14000),report('2026-12-26',1000)]
        boundary=dict(store='spinza',effective_day='2026-12-26',start_day='2026-12-23')
        counts=[receipt('2026-12-22',3650),receipt('2026-12-26',32180),receipt('2026-12-27',1000)]
        rows=collection_windows(reports,counts,[boundary])
        self.assertEqual(rows['spinza','2026-12-22']['declared'],3650)
        self.assertEqual(rows['spinza','2026-12-26']['declared'],32180)
        self.assertEqual(rows['spinza','2026-12-26']['report_start'],'2026-12-23')
        self.assertEqual(rows['spinza','2026-12-27']['declared'],1000)
        self.assertEqual(rows['spinza','2026-12-27']['report_start'],'2026-12-26')

class CollectionBoundaryPageTests(CashCollectionPageTests):
    def test_admin_correction_changes_preview_without_recording_money(self):
        self.add_report('2026-11-20',1000);self.add_report('2026-11-21',2000)
        page=self.client.get('/contanti-nei-negozi/incassi?day=2026-11-22')
        csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        response=self.client.post('/contanti-nei-negozi/incassi/periodo',data=dict(csrf=csrf,day='2026-11-22',store='spinza',start_day='2026-11-21',notes='Ritiri precedenti già effettuati'),follow_redirects=False)
        self.assertEqual(response.status_code,303)
        page=self.client.get(response.headers['location'])
        self.assertIn('20,00 €',page.text)
        self.assertIn('Report dal 2026-11-21 al 2026-11-21',page.text)
        self.assertEqual(len(self.sql('SELECT * FROM cash_store_receipts')),0)
        self.assertEqual(len(self.sql('SELECT * FROM cash_collection_boundaries')),1)
        self.assertEqual(self.client.post('/contanti-nei-negozi/incassi/periodo',data=dict(csrf='wrong')).status_code,403)
        self.add_count('2026-11-22',2000)
        self.assertEqual(self.client.post('/contanti-nei-negozi/incassi/periodo',data=dict(csrf=csrf,day='2026-11-22',store='spinza',start_day='2026-11-20',notes='Test')).status_code,409)

def shifted(day,cash,end,ident,initial=10600,cumulative=None,store='spinza'):
    r=report(day,cash,store)
    r.update(id=ident,start_time='11:00' if end<'17:00' else '18:00',end_time=end,initial_cents=initial,
             cumulative_json=json.dumps([dict(name='Cash',cents=cash if cumulative is None else cumulative,fund_mode='included')]))
    return r


class CollectionMomentTests(unittest.TestCase):
    def test_midday_with_skipped_day_matches_drawer_and_next_count_only_covers_evening(self):
        rows=[shifted('2026-12-28',12420,'22:00',1),shifted('2026-12-29',49230,'23:00',2,initial=23000),
              shifted('2026-12-30',8520,'15:15',3,initial=72230),shifted('2026-12-30',10000,'22:00',4,initial=72230,cumulative=18520)]
        first=receipt('2026-12-28',36520)
        midday=dict(receipt('2026-12-30',70150),collection_time='16:00',retained_fund_cents=10600)
        next_day=receipt('2026-12-31',10000)
        results=collection_windows(rows,[first,midday,next_day])
        noon=results['spinza','2026-12-30']
        self.assertEqual((noon['declared'],noon['difference'],noon['drawer_cash']),(70150,0,80750))
        self.assertEqual(noon['report_end'],'2026-12-30')
        self.assertEqual(results['spinza','2026-12-31']['declared'],10000)
        self.assertEqual(results['spinza','2026-12-31']['difference'],0)
        # Choosing a time before lunch excludes that turn as well as the dinner.
        early=dict(midday,collection_time='10:00')
        self.assertEqual(collection_windows(rows,[first,early])['spinza','2026-12-30']['declared'],61630)
    def test_san_felice_one_euro_difference_and_held_cash_not_counted_twice(self):
        rows=[shifted('2026-12-28',22150,'22:20',1,initial=10500),shifted('2026-12-30',27650,'15:00',2)]
        actual=dict(receipt('2026-12-30',27750),collection_time='16:00',retained_fund_cents=10600)
        row=collection_windows(rows,[receipt('2026-12-28',14900),actual])['spinza','2026-12-30']
        self.assertEqual(row['declared'],27650)
        self.assertEqual(row['difference'],100)
        self.assertEqual(row['missing_days'],1)
        self.assertTrue(row['drawer_mode'])
    def test_current_drawer_not_reused_after_a_previous_pickup_in_same_report_day(self):
        reports=[shifted('2026-12-30',1000,'15:00',1),shifted('2026-12-30',2000,'22:00',2,cumulative=3000)]
        noon=dict(receipt('2026-12-30',1000),collection_time='16:00',retained_fund_cents=10600)
        next_pickup=dict(receipt('2026-12-31',2000),collection_time='10:00',retained_fund_cents=10600)
        row=collection_windows(reports,[noon,next_pickup])['spinza','2026-12-31']
        self.assertEqual(row['declared'],2000)
        self.assertFalse(row['drawer_mode'])
    def test_overnight_shift_is_not_included_in_a_lunch_pickup(self):
        r=shifted('2026-12-30',1000,'01:00',1);r['start_time']='22:00'
        self.assertIsNone(collection_windows([r],[dict(receipt('2026-12-30',0),collection_time='16:00')])['spinza','2026-12-30']['declared'])
        self.assertEqual(collection_windows([r],[receipt('2026-12-31',1000)])['spinza','2026-12-31']['declared'],1000)
        before_end=dict(receipt('2026-12-31',0),collection_time='00:15')
        self.assertIsNone(collection_windows([r],[before_end])['spinza','2026-12-31']['declared'])
        self.assertEqual(collection_windows([r],[before_end,receipt('2027-01-01',1000)])['spinza','2027-01-01']['declared'],1000)


class CollectionMomentPageTests(unittest.TestCase):
    setUp=CashCollectionPageTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def test_preview_save_and_following_day_cutoff_are_consistent(self):
        self.sql("INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)",('spinza','2026-11-20',json.dumps([dict(name='Cash',cents=8520)]),8520,'','testadmin','2026-11-20','moment-test'))
        rid=self.sql('SELECT id FROM closure_reports')[0]['id']
        self.sql('INSERT INTO closure_report_shifts VALUES(?,?,?)',(rid,'11:00','15:15'))
        self.sql('INSERT INTO closure_report_cash_funds VALUES(?,?)',(rid,72230))
        self.sql('INSERT INTO closure_report_cumulative VALUES(?,?)',(rid,json.dumps([dict(name='Cash',cents=8520,fund_mode='included')])))
        page=self.client.get('/contanti-nei-negozi/incassi?day=2026-11-20&at=16:00')
        self.assertEqual(page.status_code,200)
        self.assertIn('701,50 €',page.text)
        self.assertIn('Orario del ritiro',page.text)
        csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        response=self.client.post('/contanti-nei-negozi/incassi',data=dict(csrf=csrf,day='2026-11-20',at='16:00',spinza='701,50',fund_spinza='106'),follow_redirects=False)
        self.assertEqual(response.status_code,303,response.text)
        row=self.sql('SELECT * FROM cash_store_receipts')[0]
        self.assertEqual(row['collection_time'],'16:00');self.assertEqual(row['retained_fund_cents'],10600)
        self.assertIn('Conforme',self.client.get(response.headers['location']).text)
        self.assertEqual(self.client.get('/contanti-nei-negozi/incassi?day=2026-11-20&at=25:00').status_code,422)
        tomorrow=self.client.get('/contanti-nei-negozi/incassi?day=2026-11-21')
        # The previous lunch is not available for a second withdrawal.
        self.assertNotIn('701,50 €</strong></p>',tomorrow.text)
        self.login(2)
        self.assertEqual(self.client.get('/contanti-nei-negozi/incassi?day=2026-11-20&at=16:00').status_code,403)
