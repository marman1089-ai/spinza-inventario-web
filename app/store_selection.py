"""Admin display selection, independent of permissions and write destinations."""
import sys


def selected(request=None):
    if request is None:
        module=sys.modules.get('app.main')
        context=getattr(module,'_render_request',None)
        request=context.get() if context is not None else None
    if request is None or request.session.get('user',{}).get('role')!='admin':return ()
    if request.session.get('active_store')!='ALL':return ()
    values=request.session.get('active_stores',[])
    valid=('spinza','reburger_maggio','reburger_camaldoli')
    keys=tuple(k for k in valid if k in values)
    return keys if 1<len(keys)<len(valid) else ()


def includes(store,scope='ALL'):
    keys=selected() if scope=='ALL' else (scope,)
    return not keys or store in keys


def rows(values,scope='ALL'):
    return [row for row in values if includes(row.get('store'),scope)]


def where(scope,placeholder,column='store'):
    keys=selected() if scope=='ALL' else (scope,)
    if not keys:return '1=1',()
    return column+' IN ('+','.join(placeholder for _ in keys)+')',keys
