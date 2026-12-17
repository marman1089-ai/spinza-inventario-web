"""Shop reference points for an on-demand, browser-local location warning."""
import math
import secrets
from fastapi import Request, HTTPException
from fastapi.responses import RedirectResponse
from .db import connect, using_postgres

def ph(): return '%s' if using_postgres() else '?'
def schema(cur):
    cur.execute('''CREATE TABLE IF NOT EXISTS closure_store_locations (
        store TEXT PRIMARY KEY, latitude DOUBLE PRECISION NOT NULL,
        longitude DOUBLE PRECISION NOT NULL, updated_by TEXT NOT NULL)''')
def locations(cur,stores):
    return [dict(store=r['store'],label=stores[r['store']],latitude=r['latitude'],longitude=r['longitude'])
            for r in cur.execute('SELECT * FROM closure_store_locations').fetchall() if r['store'] in stores]

def install(app,api):
    def admin(request):
        user=api['require_login'](request)
        if not user or user.get('role')!='admin':raise HTTPException(403,'Solo amministratore.')
        return user
    def csrf(request):return request.session.setdefault('closure_locations_csrf',secrets.token_urlsafe(32))
    @app.get('/report-chiusura/posizioni')
    def settings(request:Request,saved:bool=False):
        user=admin(request)
        with connect() as conn:points=locations(conn.cursor(),api['STORES'])
        return api['render']('closure_locations.html',request=request,user=user,stores=api['STORES'],points={p['store']:p for p in points},csrf=csrf(request),saved=saved)
    @app.post('/report-chiusura/posizioni')
    async def save(request:Request):
        user=admin(request);form=await request.form()
        if not secrets.compare_digest(str(form.get('csrf','')),csrf(request)):raise HTTPException(403,'Ricarica la pagina.')
        store=str(form.get('store',''))
        try:lat=float(str(form.get('latitude','')).replace(',','.'));lon=float(str(form.get('longitude','')).replace(',','.'))
        except ValueError:raise HTTPException(422,'Inserisci latitudine e longitudine valide.')
        if store not in api['STORES'] or store=='ALL' or not math.isfinite(lat) or not math.isfinite(lon) or not -90<=lat<=90 or not -180<=lon<=180:
            raise HTTPException(422,'Posizione non valida.')
        with connect() as conn:
            conn.cursor().execute(f'''INSERT INTO closure_store_locations(store,latitude,longitude,updated_by) VALUES({','.join([ph()]*4)})
                ON CONFLICT(store) DO UPDATE SET latitude=excluded.latitude,longitude=excluded.longitude,updated_by=excluded.updated_by''',(store,lat,lon,user['username']))
        return RedirectResponse('/report-chiusura/posizioni?saved=true',303)
