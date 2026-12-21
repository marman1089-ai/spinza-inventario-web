import unittest
import test_fatture_cloud as fixture
from app import db,expense_program as program


class SnapshotTests(unittest.TestCase):
    setUp=fixture.CloudTests.setUp
    login=fixture.CloudTests.login
    sql=fixture.CloudTests.sql
    def test_revision_check_reuses_bytes_and_refreshes_immediately_on_change(self):
        self.sql("INSERT INTO expense_program_state VALUES(1,?,1,'test','2026-12-21')",(b'first',))
        statements=[]
        with db.connect() as conn:
            real=conn.cursor()
            class Cursor:
                def execute(self,sql,args=()):
                    statements.append(sql)
                    return real.execute(sql,args)
            cur=Cursor()
            self.assertEqual(program.read_snapshot(cur),b'first')
            self.assertEqual(program.read_snapshot(cur),b'first')
            self.assertEqual(sum(sql.startswith('SELECT data,') for sql in statements),1)
            real.execute('UPDATE expense_program_state SET data=?,revision=revision+1 WHERE id=1',(b'updated',))
            self.assertEqual(program.read_snapshot(cur),b'updated')
            self.assertEqual(sum(sql.startswith('SELECT data,') for sql in statements),2)
