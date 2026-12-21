import re,unittest
from unittest.mock import patch
from starlette.requests import Request
import test_control
from app import main


class ClassificationTests(unittest.TestCase):
    def test_keyword_optimization_preserves_word_boundaries_and_accents(self):
        for keyword in ['ENI','caffè','paid by','METRO','rent','f24','bonifico','']:
            normalized=main._normalize_signature(keyword)
            for source in ['Renis extra ore','ENI luce','Caffe e METRO','rent villani','paid by Amza','bonificovari f24','']:
                value=main._normalize_signature(source)
                if not normalized:expected=False
                elif len(normalized)<=4 or ' ' in normalized or normalized in {'rent','eni','tim','bit','pos','coin','coins'}:
                    expected=re.search(r'(?<![a-z0-9])'+re.escape(normalized)+r'(?![a-z0-9])',value) is not None
                else:expected=normalized in value
                self.assertEqual(main._keyword_matches_normalized(value,keyword),expected,(source,keyword))

    def test_category_memo_is_request_local_and_invalidates_changed_fields(self):
        request=Request({'type':'http','session':{}});token=main._render_request.set(request)
        try:
            row={'category':'Varie','supplier':'Metro','notes':'Merce'}
            with patch.object(main,'_expense_family_uncached',wraps=main._expense_family_uncached) as classify:
                first=main._expense_family(row)
                self.assertEqual(main._expense_family(dict(row)),first)
                self.assertEqual(classify.call_count,1)
                main._expense_family(dict(row,notes='Altra merce'))
                self.assertEqual(classify.call_count,2)
        finally:main._render_request.reset(token)
