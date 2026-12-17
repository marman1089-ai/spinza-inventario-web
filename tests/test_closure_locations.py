import re
import test_control as fixture
class ClosureLocationTests(fixture.unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def test_admin_can_configure_but_staff_cannot_and_gps_is_not_posted(self):
        page=self.client.get('/report-chiusura/posizioni');self.assertEqual(page.status_code,200)
        csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        fields=dict(csrf=csrf,store='spinza',latitude='43.76',longitude='11.24')
        for change in [{'csrf':'bad'},{'latitude':'NaN'},{'longitude':'181'},{'store':'ALL'}]:
            self.assertIn(self.client.post('/report-chiusura/posizioni',data={**fields,**change}).status_code,(403,422))
        self.assertEqual(self.sql('SELECT * FROM closure_store_locations'),[])
        self.assertEqual(self.client.post('/report-chiusura/posizioni',data=fields,follow_redirects=False).status_code,303)
        self.assertEqual(len(self.sql('SELECT * FROM closure_store_locations')),1)
        self.login(2)
        self.assertEqual(self.client.get('/report-chiusura/posizioni').status_code,403)
        self.assertEqual(self.client.post('/report-chiusura/posizioni',data=fields).status_code,403)
        page=self.client.get('/report-chiusura')
        self.assertIn('closing-location-config',page.text);self.assertIn('43.76',page.text)
        self.assertNotIn('name="latitude"',page.text);self.assertNotIn('name="longitude"',page.text)

    def test_move_report_to_an_allowed_shop_preserves_values_and_is_idempotent(self):
        self.sql("INSERT INTO user_store_access(user_id,store) VALUES(2,'spinza')")
        self.sql("INSERT INTO user_store_access(user_id,store) VALUES(2,'reburger_camaldoli')")
        self.login(2)
        page=self.client.get('/report-chiusura')
        csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        fields=dict(csrf=csrf,store='reburger_camaldoli',location_switch_from='spinza',submission='S'*43,closure_date=self.dt,
                    shift_start='10:00',shift_end='16:00',channel=['POS','Cash'],amount=['123.45','67.89'],notes='VALORI CONSERVATI')
        denied=self.client.post('/report-chiusura/salva',data={**fields,'store':'reburger_maggio'})
        self.assertEqual(denied.status_code,403)
        for _ in range(2):
            response=self.client.post('/report-chiusura/salva',data=fields,follow_redirects=False)
            self.assertEqual(response.status_code,303,response.text)
        rows=self.sql('SELECT * FROM closure_reports')
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['store'],rows[0]['total_cents'],rows[0]['notes']),('reburger_camaldoli',19134,'VALORI CONSERVATI'))
        self.assertEqual(self.client.get(response.headers['location']).status_code,200)
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM cash_entries WHERE store='spinza'")[0]['n'],0)
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM cash_entries WHERE store='reburger_camaldoli'")[0]['n'],2)
