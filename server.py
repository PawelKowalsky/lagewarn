#!/usr/bin/env python3
"""Lagewarn — HTTP-Dienst (nur Standardbibliothek).

Läuft auf v53970 (systemd lagewarn.service), veröffentlicht über Caddy unter
https://v53970.1blu.de/lagewarn/.

  GET  /lagewarn/              Webseite (Skala, Karte, Infofenster, Verlauf)
  GET  /lagewarn/api/lage      aktuelle Lage (Skala, Gruppen, Quellen, Geo, Verlauf)
  GET  /lagewarn/api/stream    Server-Sent-Events: jede Änderung sofort, Herzschlag alle 15 s
  GET  /lagewarn/api/verlauf   30-Tage-Verlauf (?tage=30)
  POST /lagewarn/api/feedback  {"text": "war nichts"} — Fehlalarm melden
  POST /lagewarn/api/testalarm Testalarm aufs Handy
  GET  /lagewarn/app.apk       Android-App
  GET  /lagewarn/health        Lebenszeichen
"""
import html
import json
import os
import sqlite3
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASIS = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASIS, 'lage.db')
WEB = os.path.join(BASIS, 'web', 'index.html')
APK = os.path.join(BASIS, 'lagewarn.apk')
PORT = int(os.environ.get('LAGEWARN_PORT', '8777'))
HOST = '0.0.0.0'
STUFEN_TEXT = ['Ruhig', 'Beobachten', 'Erhöht', 'Hoch', 'Kritisch']
STUFEN_KURZ = ['ruhig', 'beobachten', 'erhoeht', 'hoch', 'kritisch']
GRUPPEN = [('cyber', 'Cyber'), ('netz', 'Netz und eigene Systeme'),
           ('natur', 'Natur und Bevölkerung'), ('militaer', 'Militär und Weltlage')]


_post_schluessel = {}
_post_sperre = threading.Lock()


def post_erlaubt(ip, max_pro_minute=12):
    jetzt = time.time()
    with _post_sperre:
        liste = [t for t in _post_schluessel.get(ip, []) if jetzt - t < 60]
        if len(liste) >= max_pro_minute:
            _post_schluessel[ip] = liste
            return False
        liste.append(jetzt)
        _post_schluessel[ip] = liste
        return True


def lade_rueckblick(tage):
    c = sqlite3.connect(DB, timeout=20)
    grenze = time.time() - tage * 86400
    alarme = [{'ts': r[0], 'stufe': r[1], 'text': r[2]}
              for r in c.execute('SELECT ts, stufe, text FROM alarme WHERE ts>=? ORDER BY ts DESC LIMIT 200',
                                 (grenze,))]
    feedback = c.execute('SELECT COUNT(*) FROM feedback WHERE ts>=?', (grenze,)).fetchone()[0]
    c.close()
    return {'tage': tage, 'alarme': alarme, 'fehlalarme': feedback}


def roh_wert(c, name, standard=None):
    try:
        r = c.execute('SELECT wert FROM roh WHERE name=?', (name,)).fetchone()
        return json.loads(r[0]) if r else standard
    except Exception:
        return standard


def lade_lage():
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    zustand = {r['name']: r['best'] for r in c.execute('SELECT name, best FROM zustand')}
    quellen = []
    for r in c.execute('SELECT * FROM aktuell ORDER BY gruppe, labor, id'):
        quellen.append({
            'id': r['id'], 'gruppe': r['gruppe'], 'label': r['label'],
            'level': r['level'], 'wert': r['wert'], 'text': r['text'],
            'url': r['url'], 'status': r['status'], 'labor': bool(r['labor']),
            'alter_sek': int(time.time()) - (r['ts'] or 0),
        })
    verlauf = [[r['ts'], r['gesamt']] for r in c.execute(
        'SELECT ts, gesamt FROM verlauf ORDER BY ts DESC LIMIT 576')][::-1]
    r = c.execute('SELECT * FROM verlauf ORDER BY ts DESC LIMIT 1').fetchone()
    blind = []
    for b in c.execute('SELECT id, ts FROM blindstart'):
        blind.append({'id': b['id'], 'seit': int(time.time()) - b['ts']})
    geo = [{'typ': g['typ'], 'lat': g['lat'], 'lon': g['lon'], 'titel': g['titel'],
            'url': g['url']} for g in c.execute('SELECT * FROM geo')]
    fusion = roh_wert(c, 'fusion', {}) or {}
    testalarm = roh_wert(c, 'testalarm', 0) or 0
    try:
        nachlauf = float(roh_wert(c, 'nachlauf', 0) or 0)
    except Exception:
        nachlauf = 0
    nachlauf_bis = int(nachlauf + 12 * 3600) if nachlauf else 0
    feedback_anzahl = c.execute('SELECT COUNT(*) FROM feedback WHERE ts>?',
                                (time.time() - 30 * 86400,)).fetchone()[0]
    alarme_30d = c.execute('SELECT COUNT(*) FROM alarme WHERE stufe>=1 AND ts>?',
                           (time.time() - 30 * 86400,)).fetchone()[0]
    letzter_alarm = c.execute('SELECT ts, stufe, text FROM alarme ORDER BY ts DESC LIMIT 1').fetchone()
    c.close()
    gruppen = []
    for gid, name in GRUPPEN:
        gruppen.append({'id': gid, 'name': name, 'stufe': zustand.get(gid, 0),
                        'text': STUFEN_TEXT[zustand.get(gid, 0)],
                        'fusion': (fusion.get('gruppen') or {}).get(gid, 0),
                        'tempo': (fusion.get('tempo') or {}).get(gid, 0),
                        'quellen': [q['id'] for q in quellen if q['gruppe'] == gid]})
    gesamt = zustand.get('gesamt', 0)
    return {
        'ts': int(time.time()),
        'stand': r['ts'] if r else None,
        'seq': r['ts'] if r else 0,
        'stufe': gesamt, 'stufe_text': STUFEN_TEXT[gesamt], 'stufe_kurz': STUFEN_KURZ[gesamt],
        'alarm': gesamt >= 2,
        'gruppen': gruppen, 'quellen': quellen, 'verlauf': verlauf,
        'blind': [b['id'] for b in blind], 'blind_seit': blind,
        'geo': geo,
        'testalarm': testalarm,
        'nachlauf_bis': nachlauf_bis,
        'fehlalarme': feedback_anzahl, 'alarme_30d': alarme_30d,
        'letzter_alarm': ({'ts': letzter_alarm['ts'], 'stufe': letzter_alarm['stufe'],
                           'text': letzter_alarm['text'][:400]} if letzter_alarm else None),
    }


def lade_verlauf(tage):
    c = sqlite3.connect(DB, timeout=20)
    grenze = time.time() - tage * 86400
    eimer = {}
    for ts, s, cy, ne, na, mi in c.execute(
            'SELECT ts, gesamt, cyber, netz, natur, militaer FROM verlauf WHERE ts>=? ORDER BY ts', (grenze,)):
        schluessel = int(ts // (10 * 60))
        eimer[schluessel] = [ts, s, cy, ne, na, mi]
    c.close()
    return [[e[0], e[1], e[2], e[3], e[4], e[5]] for e in eimer.values()]


def baue_bericht():
    """Selbsttragender HTML-Lagebericht (offline lesbar, druckbar)."""
    lage = lade_lage()
    farben = ['#2ea043', '#d29922', '#f0883e', '#e5534b', '#ff4d6d']
    stand = time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(lage['stand'] or time.time()))
    kopf = (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Lagebericht - Lagewarn</title>'
        '<style>body{font-family:system-ui,sans-serif;background:#fff;color:#111;margin:24px;max-width:760px}'
        'h1{font-size:1.4rem}h2{font-size:.75rem;letter-spacing:.1em;text-transform:uppercase;color:#666;margin-top:22px}'
        '.skala{font-size:2.6rem;font-weight:800;color:%s}'
        '.gr{display:flex;justify-content:space-between;border-bottom:1px solid #ddd;padding:6px 0}'
        '.q{margin:4px 0}.st{font-weight:700}.lbl{font-size:.7rem;border:1px solid #999;border-radius:9px;padding:1px 5px}'
        'small{color:#666}</style></head><body>'
        '<h1>Lagewarn - Lagebericht</h1>'
        '<p>Stand: %s</p>'
        '<h2>Warnstufe</h2>'
        '<div class="skala">Stufe %d - %s</div>'
        '<p><small>Skala: 0 ruhig - 1 beobachten - 2 erhoeht (Alarm) - 3 hoch - 4 kritisch</small></p>'
        '<h2>Bereiche</h2>'
    ) % (farben[lage['stufe']], html.escape(stand), lage['stufe'], html.escape(lage['stufe_text']))
    teile = [kopf]
    for g in lage['gruppen']:
        teile.append('<div class="gr"><span>%s</span><span><b>%s</b> (Stufe %s)</span></div>'
                     % (html.escape(g['name']), html.escape(g['text']), g['stufe']))
    teile.append('<h2>Quellen</h2>')
    for q in lage['quellen']:
        lvl = '-' if q['level'] is None else str(q['level'])
        marke = 'labor' if q['labor'] else ('blind' if q['status'] == 'blind' else '')
        teile.append('<div class="q"><span class="st">[%s] %s</span> %s <span class="lbl">%s</span>'
                     % (lvl, html.escape(q['label']), html.escape(q['text']), marke))
        if q.get('url'):
            teile.append(' <small>%s</small>' % html.escape(q['url']))
        teile.append('</div>')
    if lage.get('letzter_alarm'):
        la = lage['letzter_alarm']
        teile.append('<h2>Letzter Alarm</h2><p>%s - Stufe %s<br><small>%s</small></p>'
                     % (html.escape(time.strftime('%d.%m.%Y %H:%M', time.localtime(la['ts']))),
                        la['stufe'], html.escape(la['text'])))
    teile.append('<hr><p><small>Erzeugt von Lagewarn (https://v53970.1blu.de/lagewarn/). '
                 'Lagebild, keine Vorhersage. Dieser Bericht funktioniert ohne Netz.</small></p></body></html>')
    return ''.join(teile)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _sende(self, code, daten, typ, kopf=None):
        self.send_response(code)
        self.send_header('Content-Type', typ)
        self.send_header('Content-Length', str(len(daten)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Access-Control-Allow-Origin', '*')
        for k, v in (kopf or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(daten)

    def _lies_json(self):
        try:
            laenge = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(laenge) if laenge else b'{}'
            return json.loads(body.decode('utf-8') or '{}')
        except Exception:
            return {}

    def _strom(self):
        """Server-Sent-Events: Lage bei jeder Änderung, Herzschlag alle 15 s."""
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'keep-alive')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()
        letzte_seq = None
        letzter_schlag = 0
        try:
            while True:
                jetzt = time.time()
                lage = lade_lage()
                seq = lage.get('seq') or 0
                if seq != letzte_seq:
                    letzte_seq = seq
                    nutzlast = json.dumps(lage, ensure_ascii=False).encode('utf-8')
                    self.wfile.write(b'event: lage\ndata: ' + nutzlast + b'\n\n')
                    self.wfile.flush()
                    letzter_schlag = jetzt
                elif jetzt - letzter_schlag >= 15:
                    self.wfile.write(b': ping %d\n\n' % int(jetzt))
                    self.wfile.flush()
                    letzter_schlag = jetzt
                time.sleep(2)
        except (BrokenPipeError, ConnectionResetError, ValueError):
            return

    def do_GET(self):
        pfad, _, ab = self.path.partition('?')
        if pfad.startswith('/lagewarn'):
            pfad = pfad[len('/lagewarn'):]
        if pfad in ('', '/', '/index.html'):
            try:
                with open(WEB, 'rb') as f:
                    self._sende(200, f.read(), 'text/html; charset=utf-8')
            except OSError:
                self._sende(404, b'keine Seite', 'text/plain')
            return
        if pfad == '/app.apk':
            try:
                with open(APK, 'rb') as f:
                    self._sende(200, f.read(), 'application/vnd.android.package-archive')
            except OSError:
                self._sende(404, b'keine APK', 'text/plain')
            return
        if pfad == '/health':
            self._sende(200, json.dumps({'ok': True, 'ts': int(time.time())}).encode(),
                        'application/json; charset=utf-8')
            return
        if pfad == '/api/stream':
            self._strom()
            return
        if pfad.startswith('/api/lage'):
            try:
                self._sende(200, json.dumps(lade_lage(), ensure_ascii=False).encode('utf-8'),
                            'application/json; charset=utf-8')
            except Exception as e:
                self._sende(500, json.dumps({'fehler': str(e)}).encode(), 'application/json')
            return
        if pfad.startswith('/api/rueckblick'):
            try:
                q = parse_qs(ab or '')
                tage = float((q.get('tage') or ['30'])[0])
                self._sende(200, json.dumps(lade_rueckblick(tage), ensure_ascii=False).encode(),
                            'application/json; charset=utf-8')
            except Exception as e:
                self._sende(500, json.dumps({'fehler': str(e)}).encode(), 'application/json')
            return
        if pfad == '/bericht':
            try:
                self._sende(200, baue_bericht().encode('utf-8'), 'text/html; charset=utf-8')
            except Exception as e:
                self._sende(500, ('Fehler: ' + str(e)).encode(), 'text/plain')
            return
        if pfad.startswith('/api/verlauf'):
            try:
                q = parse_qs(ab or '')
                tage = float((q.get('tage') or ['30'])[0])
                self._sende(200, json.dumps(lade_verlauf(tage)).encode(),
                            'application/json; charset=utf-8')
            except Exception as e:
                self._sende(500, json.dumps({'fehler': str(e)}).encode(), 'application/json')
            return
        self._sende(404, b'nicht gefunden', 'text/plain')

    def do_POST(self):
        pfad = self.path.split('?')[0]
        if pfad.startswith('/lagewarn'):
            pfad = pfad[len('/lagewarn'):]
        daten = self._lies_json()          # Body immer zuerst lesen, sonst bleibt er im Puffer
        self.close_connection = True
        herkunft = self.headers.get('Origin', '')
        if herkunft and herkunft.split('//')[-1].split('/')[0] != self.headers.get('Host', ''):
            self._sende(403, b'{"fehler":"herkunft"}', 'application/json')
            return
        if not post_erlaubt(self.client_address[0]):
            self._sende(429, b'{"fehler":"zu viel"}', 'application/json')
            return
        if pfad == '/api/feedback':
            try:
                c = sqlite3.connect(DB, timeout=20)
                c.execute('INSERT INTO feedback(ts, text) VALUES(?,?)',
                          (int(time.time()), str(daten.get('text', ''))[:300]))
                c.commit()
                c.close()
                self._sende(200, b'{"ok":true}', 'application/json')
            except Exception as e:
                self._sende(500, json.dumps({'fehler': str(e)}).encode(), 'application/json')
            return
        if pfad == '/api/testalarm':
            try:
                c = sqlite3.connect(DB, timeout=20)
                c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                          ('testalarm', int(time.time()), json.dumps(int(time.time()))))
                c.commit()
                c.close()
                self._sende(200, b'{"ok":true}', 'application/json')
            except Exception as e:
                self._sende(500, json.dumps({'fehler': str(e)}).encode(), 'application/json')
            return
        self._sende(404, b'nicht gefunden', 'text/plain')


if __name__ == '__main__':
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()