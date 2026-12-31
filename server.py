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
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASIS = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASIS, 'lage.db')
WEB = os.path.join(BASIS, 'web', 'index.html')
APK = os.path.join(BASIS, 'lagewarn-debug.apk')
PORT = int(os.environ.get('LAGEWARN_PORT', '8777'))
HOST = '0.0.0.0'
STUFEN_TEXT = ['Ruhig', 'Beobachten', 'Erhöht', 'Hoch', 'Kritisch']
STUFEN_KURZ = ['ruhig', 'beobachten', 'erhoeht', 'hoch', 'kritisch']
GRUPPEN = [('cyber', 'Cyber'), ('netz', 'Netz und eigene Systeme'),
           ('natur', 'Natur und Bevölkerung'), ('militaer', 'Militär und Weltlage')]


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
        daten = self._lies_json()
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