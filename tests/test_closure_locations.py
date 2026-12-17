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
