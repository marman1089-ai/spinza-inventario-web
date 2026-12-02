import unittest
from app.cash_treasury import company_cash_balances

def receipt(day,store,value):return dict(day=day,store=store,amount_cents=value)
def expense(day,sc=0,reburger=0):return dict(day=day,sc_cents=sc,reburger_cents=reburger)
def loan(day,lender,borrower,value):return dict(day=day,lender=lender,borrower=borrower,amount_cents=value,notes='')

class CompanyCashBalancesTests(unittest.TestCase):
    def calculate(self,receipts,expenses,loans=()):
        rows,_,moves=company_cash_balances(receipts,expenses,loans)
        self.assertEqual(rows[2]['balance'],sum(r['amount_cents'] for r in receipts)-sum(r['sc_cents']+r['reburger_cents'] for r in expenses))
        for row in rows[:2]:
            self.assertFalse(row['debt']>0 and row['balance']>0)
        return rows,moves
    def test_cash_accumulates_only_after_full_repayment_and_new_spending_borrows_again(self):
        receipts=[receipt('01','reburger_maggio',20000),receipt('02','spinza',4000)]
        expenses=[expense('01',sc=10000)]
        rows,_=self.calculate(receipts,expenses)
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(0,6000))
        receipts.append(receipt('03','spinza',8000))
        rows,_=self.calculate(receipts,expenses)
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(2000,0))
        expenses.append(expense('04',sc=5000))
        rows,_=self.calculate(receipts,expenses)
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(0,3000))
    def test_returned_cash_and_opposing_debt_do_not_leave_cash_with_unpaid_debt(self):
        rows,moves=self.calculate([receipt('01','reburger_maggio',20000)],[],[
            loan('01','reburger','sc',10000)])
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(0,0))
        self.assertTrue(any(m['kind']=='Rimborso automatico' for m in moves))
    def test_expenses_before_repayment_and_unfunded_shortfall_remains_visible(self):
        rows,_=self.calculate([receipt('01','reburger_maggio',10000),receipt('02','spinza',8000)],
                              [expense('01',sc=15000),expense('02',sc=3000)])
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(0,10000))
        rows,_=self.calculate([], [expense('01',sc=5000)])
        self.assertEqual(rows[0]['uncovered'],5000)
    def test_later_partner_income_covers_existing_shortfall(self):
        rows,_=self.calculate([receipt('02','reburger_maggio',5000)],[expense('01',sc=3000)])
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[0]['uncovered']),(0,3000,0))

    def test_opposing_loans_are_offset_without_changing_total_cash(self):
        rows,moves=self.calculate([receipt('01','reburger_maggio',20000)],[],[
            loan('01','reburger','sc',10000),loan('01','sc','reburger',3000)])
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[1]['credit']),(0,0,0))
        self.assertTrue(any(m['kind']=='Compensazione prestiti' and m['amount_cents']==3000 for m in moves))

    def test_external_funding_records_debt_without_initial_cash_transfer(self):
        external=dict(loan('01','reburger','sc',10000),funding='external')
        rows,moves=self.calculate([receipt('01','reburger_maggio',20000)],[],[external])
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[1]['balance'],rows[1]['credit']),(0,10000,20000,10000))
        self.assertEqual(moves[0]['kind'],'Prestito con altri fondi')
        rows,moves=self.calculate([receipt('01','reburger_maggio',20000),receipt('02','spinza',4000),receipt('03','spinza',8000)],[],[external])
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[1]['balance']),(2000,0,30000))

    def test_external_funding_can_repay_from_existing_cash_after_expenses(self):
        external=dict(loan('02','reburger','sc',10000),funding='external')
        rows,_=self.calculate([receipt('01','spinza',8000)],[expense('02',sc=3000)],[external])
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[1]['balance']),(0,5000,5000))

    def test_timeline_negative_position_descriptions_and_event_snapshots(self):
        receipts=[receipt('2026-11-01','reburger_maggio',100000)]
        expenses=[dict(expense('2026-11-01',sc=20000),description='Acquisto forno'),dict(expense('2026-11-02',sc=30000),description='Pagamento tecnico')]
        rows,_,moves,days=company_cash_balances(receipts,expenses,[],include_days=True)
        self.assertEqual((rows[0]['balance'],rows[0]['debt'],rows[0]['net_position']),(0,50000,-50000))
        latest=days[0];self.assertEqual(latest['day'],'2026-11-02')
        self.assertEqual((latest['before']['sc']['net'],latest['after']['sc']['net']),(-20000,-50000))
        payment=next(e for e in latest['events'] if e['kind']=='Pagamento spesa')
        self.assertEqual(payment['notes'],'Pagamento tecnico')
        self.assertEqual((payment['before']['sc']['net'],payment['after']['sc']['net']),(-20000,-50000))
        advance=next(e for e in latest['events'] if e['kind']=='Prestito automatico')
        self.assertIn('Pagamento tecnico',advance['notes'])
        self.assertEqual((advance['before']['sc']['cash'],advance['after']['sc']['cash']),(-30000,0))
        self.assertEqual((advance['before']['sc']['debt'],advance['after']['sc']['debt']),(20000,50000))
        self.assertEqual(advance['lender'],'reburger')
        for day in reversed(days):
            previous=day['before']
            for event in day['events']:
                self.assertEqual(event['before'],previous)
                previous=event['after']
            self.assertEqual(previous,day['after'])

    def test_later_coverage_retains_original_expense_description_and_date(self):
        rows,_,moves,days=company_cash_balances([receipt('2026-11-03','reburger_maggio',50000)],
            [dict(expense('2026-11-01',sc=30000),description='Idraulico')],[],include_days=True)
        advance=next(m for m in moves if m['kind']=='Prestito automatico')
        self.assertIn('Idraulico (2026-11-01)',advance['notes'])
        self.assertEqual(rows[0]['net_position'],-30000)

    def test_active_debt_starts_at_unfunded_expense_before_later_advance(self):
        from app.cash_treasury import active_debt_starts
        _,_,_,days=company_cash_balances([receipt('2026-11-03','reburger_maggio',50000)],
            [dict(expense('2026-10-29',sc=30000),description='Spesa rimasta scoperta')],[],include_days=True)
        starts=active_debt_starts(days)
        self.assertEqual(starts['sc']['day'],'2026-10-29')
        self.assertIsNone(starts['reburger'])

    def test_grouped_debt_explanation_reconciles_origin_repayments_and_offsets(self):
        from app.cash_treasury import debt_explanation
        receipts=[receipt('2026-11-01','spinza',2000),receipt('2026-11-01','reburger_maggio',50000),receipt('2026-11-02','spinza',1000),receipt('2026-11-04','spinza',3000)]
        expenses=[dict(expense('2026-11-01',sc=12000),description='Pagamento collaboratore'),dict(expense('2026-11-04',reburger=43000),description='Fornitore altra azienda')]
        external=dict(loan('2026-11-03','reburger','sc',5000),funding='external')
        rows,_,_,timeline=company_cash_balances(receipts,expenses,[external],include_days=True)
        summary=debt_explanation(list(reversed(timeline)),'sc')
        self.assertEqual((summary['origin']['amount_cents'],summary['origin']['own'],summary['origin']['borrowed']),(12000,2000,10000))
        self.assertEqual(summary['origin']['description'],'Pagamento collaboratore')
        self.assertEqual((summary['total_received'],summary['repayments'],summary['offsets'],summary['remaining']),(15000,4000,0,11000))
        self.assertEqual(summary['opening_debt']+summary['total_received']-summary['repayments']-summary['offsets'],rows[0]['debt'])
        self.assertIsNone(debt_explanation([], 'sc'))

    def test_receipt_repays_before_own_spending_borrows_again(self):
        rows,_,moves,days=company_cash_balances(
            [receipt('01','reburger_maggio',20000),receipt('02','spinza',4000)],
            [expense('01',sc=10000),expense('02',sc=3000)],[],include_days=True)
        events=days[0]['events']
        self.assertEqual([e['kind'] for e in events],['Incassi contati','Rimborso automatico','Pagamento spesa','Prestito automatico'])
        self.assertEqual(events[1]['amount_cents'],4000)
        self.assertEqual(events[3]['amount_cents'],3000)
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(0,9000))

    def test_receipt_repays_before_creditors_expense_without_reverse_loan(self):
        rows,moves=self.calculate(
            [receipt('01','reburger_maggio',10000),receipt('02','spinza',4000)],
            [expense('01',sc=10000),expense('02',reburger=3000)])
        self.assertEqual((rows[0]['debt'],rows[1]['balance']),(6000,1000))
        self.assertFalse(any(m['kind']=='Compensazione prestiti' for m in moves))
        self.assertEqual(sum(m['amount_cents'] for m in moves if m['kind']=='Rimborso automatico'),4000)
