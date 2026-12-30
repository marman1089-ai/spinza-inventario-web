"""Reconcile each store's cash since its preceding physical count, in integer cents."""
import json
from bisect import bisect_left
from collections import defaultdict
from datetime import date,timedelta


def report_position(report):
    day=str(report['closure_date'])[:10]
    def minute(value):
        parts=str(value or '').split(':')
        return int(parts[0])*60+int(parts[1]) if len(parts)>=2 and parts[0].isdigit() and parts[1].isdigit() else None
    end=minute(report.get('end_time'));start=minute(report.get('start_time'))
    if end is None:end=2879  # A report without a shift cannot be assumed finished at lunch.
    elif start is not None and end<start:end+=1440
    return day,end


def read_collection_reports(cur,where,args=()):
    return cur.execute("""SELECT r.id,r.store,r.closure_date,r.created_by,r.lines_json,
        e.lines_json AS expenses_json,c.lines_json AS cumulative_json,f.initial_cents,
        s.start_time,s.end_time FROM closure_reports r
        LEFT JOIN closure_report_expenses e ON e.report_id=r.id
        LEFT JOIN closure_report_cumulative c ON c.report_id=r.id
        LEFT JOIN closure_report_cash_funds f ON f.report_id=r.id
        LEFT JOIN closure_report_shifts s ON s.report_id=r.id WHERE """+where,args).fetchall()


def covered_at(report,day,at):
    report_day,minute=report['position']
    if not at:return report_day<day
    actual_day=(date.fromisoformat(report_day)+timedelta(days=minute//1440)).isoformat()
    return (actual_day,minute%1440)<=(day,int(at[:2])*60+int(at[3:5]))


def collection_windows(reports,receipts,boundaries=()):
    by_store=defaultdict(list)
    for raw in reports:
        report=dict(raw);lines=json.loads(report['lines_json'])
        if not any(line['name']=='Cash' for line in lines):continue
        report['cash']=sum(int(line['cents']) for line in lines if line['name']=='Cash')
        report['expenses']=json.loads(report.get('expenses_json') or '[]')
        report['spent']=sum(int(line['cents']) for line in report['expenses'] if line.get('mode')!='cash_fund')
        report['position']=report_position(report)
        by_store[report['store']].append(report)
    counts=defaultdict(dict)
    for receipt in receipts:counts[receipt['store']][str(receipt['day'])[:10]]=dict(receipt)
    corrections=defaultdict(list)
    for boundary in boundaries:corrections[boundary['store']].append(dict(boundary))
    result={}
    for store,store_counts in counts.items():
        store_reports=by_store[store];dates=sorted({r['position'][0] for r in store_reports});previous=None;lower=None;previous_receipt=None
        for day,receipt in sorted(store_counts.items()):
            at=receipt.get('collection_time') or ''
            end=day if at else (date.fromisoformat(day)-timedelta(days=1)).isoformat()
            upper=(end,int(at[:2])*60+int(at[3:5]) if at else 2880)
            start=previous or (dates[0] if dates and dates[0]<=end else end)
            applicable=[b for b in corrections[store] if str(b['effective_day'])<=day]
            if applicable:start=max(start,str(max(applicable,key=lambda b:str(b['effective_day']))['start_day']))
            boundary_start=str(max(applicable,key=lambda b:str(b['effective_day']))['start_day']) if applicable else ''
            included=[r for r in store_reports if (not boundary_start or r['position'][0]>=boundary_start)
                      and covered_at(r,day,at) and (previous_receipt is None or not covered_at(r,previous_receipt['day'],previous_receipt.get('collection_time') or ''))]
            if included:start=min(start,min(r['position'][0] for r in included))
            covered={r['position'][0] for r in included}
            cash=sum(r['cash'] for r in included);spent=sum(r['spent'] for r in included)
            expected=cash-spent if included else None
            period_days=max(0,(date.fromisoformat(end)-date.fromisoformat(start)).days+1)
            missing=max(0,period_days-len(covered))
            drawer=None;anchor=None;retained=receipt.get('retained_fund_cents')
            if at and included:
                latest=max(included,key=lambda r:(r['position'],r.get('id',0)))
                cumulative=json.loads(latest.get('cumulative_json') or '[]')
                cash_line=next((line for line in cumulative if line['name']=='Cash'),None)
                same_day=[r for r in included if r['position'][0]==latest['position'][0]]
                # Explicit physical drawer count only. Expenses need their own reconciliation;
                # never silently subtract them twice or invent a balance for an old form.
                if cash_line and cash_line.get('fund_mode')=='included' and latest.get('initial_cents') is not None and (lower is None or latest['position'][0]>lower[0]) and not any(r['expenses'] for r in same_day):
                    drawer=int(cash_line['cents'])+int(latest['initial_cents'])
                    retained=10600 if retained is None else int(retained)
                    expected=max(0,drawer-retained);anchor=latest.get('id')
            found=receipt.get('amount_cents')
            authors={r['created_by'] for r in included if r.get('created_by')}
            result[(store,day)]=dict(receipt,day=day,collection_time=at,report_start=start,report_end=end,report_day=end,
                report_days=len(covered),period_days=period_days,missing_days=missing,declared=expected,
                cash=cash if included else None,spent=spent if included else None,
                drawer_mode=drawer is not None,drawer_cash=drawer,retained_fund_cents=retained,anchor_report_id=anchor,
                fund_shortage=max(0,(retained or 0)-(drawer or 0)) if drawer is not None else 0,
                difference=found-expected if found is not None and expected is not None and (missing==0 or drawer is not None) else None,
                authors=', '.join(sorted(authors)))
            previous=day;lower=upper;previous_receipt=dict(receipt,day=day)
    return result


class CollectionIndex:
    def __init__(self,windows):
        self.rows=defaultdict(list)
        for (store,day),row in sorted(windows.items()):self.rows[store].append(row)
        self.ends={store:[r['report_end'] for r in rows] for store,rows in self.rows.items()}
    def for_report(self,store,day):
        rows=self.rows[store];index=bisect_left(self.ends.get(store,[]),day)
        if index<len(rows) and rows[index]['report_start']<=day:return rows[index]
        return None
