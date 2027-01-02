#!/usr/bin/env python3
"""Lagewarn — Sammler und Auswertung (nur Standardbibliothek).

Läuft auf v53970 per systemd-Timer (jede Minute, oneshot); langsame Quellen
werden über einen Cache im SQLite gehalten (TTL je Quelle).

Stufen: 0 ruhig, 1 beobachten, 2 erhöht (Alarm), 3 hoch, 4 kritisch.
Laborquellen werden ausgewertet, lösen aber allein keinen Alarm aus.
Hysterese: Anhebung nach 2 gleichen Messungen, aber sofort ab Kandidat 2;
Senkung nach 3. Zusätzlich Fusion: mehrere kleine Quellen zusammen ergeben
eine Stufe (Log-Odds-Summe).

Umgebungsvariablen:
  LAGEWARN_MAIL=1   Alarm- und Blindmeldungen per Mail (nur Hauptinstanz)
"""
import datetime
import email.utils
import io
import json
import os
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor

BASIS = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASIS, 'lage.db')
EIGENE_DATEI = os.path.join(BASIS, 'eigene.txt')
TOKEN_DATEI = os.environ.get('LAGEWARN_GITHUB_CRED', os.path.expanduser('~/.git-credentials'))
CF_TOKEN_DATEI = os.environ.get('LAGEWARN_CF_TOKEN', os.path.expanduser('~/.config/cloudflare/api-token'))
MAILSENDEN = os.environ.get('LAGEWARN_MAILSENDEN', '')
MAIL_AN = os.environ.get('LAGEWARN_MAIL_AN', '')
UA = 'Mozilla/5.0 (X11; Linux x86_64) lagewarn/3.0'
STUFEN = ['Ruhig', 'Beobachten', 'Erhöht', 'Hoch', 'Kritisch']
MAIL = os.environ.get('LAGEWARN_MAIL', '0') == '1'

GRUPPEN = [
    ('cyber', 'Cyber'),
    ('netz', 'Netz und eigene Systeme'),
    ('natur', 'Natur und Bevölkerung'),
    ('militaer', 'Militär und Weltlage'),
]

# Orte im Umkreis von etwa 200 km um Hamburg (fuer lokale Warnbewertung)
UMKREIS = (
    'hamburg', 'schleswig-holstein', 'nordfriesland', 'dithmarschen', 'steinburg',
    'pinneberg', 'segeberg', 'stormarn', 'herzogtum lauenburg', 'ostholstein', 'plön',
    'rendsburg', 'kiel', 'lübeck', 'neumünster', 'flensburg', 'schleswig', 'cuxhaven',
    'stade', 'harburg', 'lüneburg', 'uelzen', 'heidekreis', 'rotenburg', 'verden',
    'diepholz', 'bremen', 'bremerhaven', 'emsland', 'vechta', 'cloppenburg', 'oldenburg',
    'delmenhorst', 'osnabrück', 'ludwigslust', 'parchim', 'schwerin', 'nordwestmecklenburg',
    'rostock', 'güstrow', 'wismar', 'peine', 'wolfsburg', 'gifhorn', 'osnabrücker',
)

OTHER_HEALTH = os.environ.get('LAGEWARN_OTHER', '')

FREMDZIELE = [
    'https://www.google.com/generate_204',
    'https://www.cloudflare.com/',
    'https://www.heise.de/',
]

# Fusion: ein Level bringt so viel Log-Odds in die Gruppensumme
LO = {0: 0.0, 1: 0.35, 2: 0.95, 3: 1.70, 4: 2.60}


def hole(url, timeout=25, kopf=None):
    k = {'User-Agent': UA}
    if kopf:
        k.update(kopf)
    r = urllib.request.Request(url, headers=k)
    with urllib.request.urlopen(r, timeout=timeout) as a:
        return a.read()


def github_token():
    try:
        for line in open(TOKEN_DATEI, encoding='utf-8'):
            if 'github.com' in line:
                m = re.match(r'https://([^:]+):([^@]+)@', line.strip())
                if m:
                    return m.group(2)
    except OSError:
        pass
    return None


def db():
    c = sqlite3.connect(DB, timeout=30)
    c.execute('PRAGMA journal_mode=WAL')
    return c


def schemaiere(c):
    c.executescript('''
    CREATE TABLE IF NOT EXISTS aktuell (
        id TEXT PRIMARY KEY, ts INTEGER, gruppe TEXT, label TEXT, level INTEGER,
        wert TEXT, text TEXT, url TEXT, status TEXT, labor INTEGER);
    CREATE TABLE IF NOT EXISTS verlauf (
        ts INTEGER PRIMARY KEY, gesamt INTEGER, cyber INTEGER, netz INTEGER,
        natur INTEGER, militaer INTEGER);
    CREATE TABLE IF NOT EXISTS basiswerte (
        ts INTEGER, name TEXT, wert REAL, PRIMARY KEY (ts, name));
    CREATE TABLE IF NOT EXISTS zustand (
        name TEXT PRIMARY KEY, best INTEGER, up INTEGER, down INTEGER);
    CREATE TABLE IF NOT EXISTS roh (
        name TEXT PRIMARY KEY, ts INTEGER, wert TEXT);
    CREATE TABLE IF NOT EXISTS blindstart (id TEXT PRIMARY KEY, ts INTEGER);
    CREATE TABLE IF NOT EXISTS blindmail (id TEXT PRIMARY KEY, ts INTEGER);
    CREATE TABLE IF NOT EXISTS alarme (ts INTEGER, stufe INTEGER, gruppe TEXT, text TEXT);
    CREATE TABLE IF NOT EXISTS feedback (ts INTEGER, text TEXT);
    CREATE TABLE IF NOT EXISTS geo (ts INTEGER, typ TEXT, lat REAL, lon REAL,
        titel TEXT, url TEXT);
    ''')


# ---------------------------------------------------------- Zeit-Baseline

def bezug(name, tage=21, min_n=6):
    """Vergleichsmaß: Median derselben Stunde (Wochentag + Stunde) aus bis zu 21 Tagen.

    Nur die gleiche Stunde ist fair: eine Tagesmediane mischt Nacht und Tag und
    macht aus dem normalen Tagesanstieg einen Fehlalarm. Fehlt die Stunde noch,
    gilt "Bezug lernt noch" (Stufe 0) — lieber schweigen als falsch melden.
    """
    jetzt = time.time()
    c = db()
    try:
        zeilen = list(c.execute(
            'SELECT ts, wert FROM basiswerte WHERE name=? AND ts>=? AND wert IS NOT NULL',
            (name, jetzt - tage * 86400)))
    finally:
        c.close()
    if not zeilen:
        return None, 0, 'keine Werte'
    lt = time.localtime(jetzt)
    heute = time.strftime('%Y%m%d', lt)
    # Gleiche Tagesstunde ueber die verfuegbaren Tage hinweg (Wochentag zaehlt
    # nicht, sonst fehlt eine Woche lang jeder Bezug). Mindestens ein Wert muss
    # von einem frueheren Tag stammen — sonst waere die Basis die aktuelle Minute.
    gleich = [(ts, w) for ts, w in zeilen if time.localtime(ts).tm_hour == lt.tm_hour]
    wochenende = lt.tm_wday >= 5
    gleich_typ = [(ts, w) for ts, w in gleich
                  if (time.localtime(ts).tm_wday >= 5) == wochenende]
    for menge, art in ((gleich_typ, 'Wochenende' if wochenende else 'Werktag'), (gleich, '')):
        frueher = [w for ts, w in menge if time.strftime('%Y%m%d', time.localtime(ts)) != heute]
        tage = len({time.strftime('%Y%m%d', time.localtime(ts)) for ts, _ in menge})
        if len(menge) >= min_n and frueher:
            return (statistics.median(w for _, w in menge), len(menge),
                    'gleiche Tagesstunde%s, %d Tage' % (', ' + art if art else '', tage))
    return None, len(gleich), 'lernt noch (gleiche Tagesstunde: %d Werte)' % len(gleich)


def faktor_zu_stufe(verhaeltnis, s1=1.5, s2=2.5, s3=4.0):
    if verhaeltnis is None:
        return 0
    if verhaeltnis >= s3:
        return 3
    if verhaeltnis >= s2:
        return 2
    if verhaeltnis >= s1:
        return 1
    return 0


# ---------------------------------------------------------------- Quellen

def rss_punkte(roh_text):
    wurzel = ET.fromstring(roh_text)
    aus = []
    for it in wurzel.iter('item'):
        t = it.findtext('title') or ''
        l = it.findtext('link') or ''
        d = it.findtext('pubDate') or ''
        try:
            ts = email.utils.parsedate_to_datetime(d).timestamp()
        except Exception:
            ts = time.time()
        aus.append((t, l, ts))
    return aus


def q_bsi_wid():
    roh = hole('https://wid.cert-bund.de/content/public/securityAdvisory/rss', 30)
    punkte = rss_punkte(roh)
    jetzt = time.time()
    neu = [p for p in punkte if jetzt - p[2] <= 86400]
    sev = {'kritisch': 0, 'hoch': 0, 'mittel': 0, 'niedrig': 0}
    for t, _, _ in neu:
        m = re.search(r'\[(kritisch|hoch|mittel|niedrig)\]', t, re.I)
        if m:
            sev[m.group(1).lower()] += 1
    n = len(neu)
    med, anzahl, wie = bezug('bsi_n24')
    bez = med if med else 93.0
    faktor = n / bez if bez else 0
    lv = 0
    if faktor >= 3.0 or sev['kritisch'] >= 12:
        lv = 3
    elif faktor >= 1.8 or sev['kritisch'] >= 5:
        lv = 2
    elif faktor >= 1.3 or sev['kritisch'] >= 3:
        lv = 1
    text = ('%d neue BSI-Advisories in 24 h (kritisch %d, hoch %d, mittel %d, niedrig %d), '
            'Faktor %.2f gegen Bezug %.0f (%s, %d Werte)'
            % (n, sev['kritisch'], sev['hoch'], sev['mittel'], sev['niedrig'], faktor, bez, wie, anzahl))
    if med is None:
        text += ' — Bezug noch Startwert 93, lernt'
    text += '.'
    return dict(level=lv, wert='%d neu/24h' % n, text=text, basis='bsi_n24', basis_wert=n,
                url='https://wid.cert-bund.de/portal/wid/securityadvisory')


def q_cert_eu():
    roh = hole('https://cert.europa.eu/publications/security-advisories-rss', 25)
    punkte = rss_punkte(roh)
    jetzt = time.time()
    neu = [p for p in punkte if jetzt - p[2] <= 3 * 86400]
    n = len(neu)
    lv = 0 if n == 0 else (1 if n <= 2 else 2)
    return dict(level=lv, wert='%d/72h' % n, text='%d CERT-EU-Advisories in 72 h.' % n,
                url='https://cert.europa.eu/publications/security-advisories')


def q_kev():
    roh = hole('https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json', 30)
    d = json.loads(roh)
    jetzt = time.time()
    neu7 = 0
    je_woche = {}
    letzte = ''
    for v in d.get('vulnerabilities', []):
        try:
            t = datetime.datetime.fromisoformat(v['dateAdded'] + 'T00:00:00+00:00').timestamp()
        except Exception:
            continue
        if t >= jetzt - 7 * 86400:
            neu7 += 1
        wochen = int((jetzt - t) // (7 * 86400))
        if 0 <= wochen < 12:
            je_woche[wochen] = je_woche.get(wochen, 0) + 1
        if v['dateAdded'] > letzte:
            letzte = v['dateAdded']
    frueh = [je_woche[w] for w in range(1, min(12, max(je_woche) + 1))] if je_woche else []
    median = statistics.median(frueh) if len(frueh) >= 4 else None
    bez = median if median else 15.0
    faktor = neu7 / bez if bez else 0
    lv = 0
    if faktor >= 4.0:
        lv = 3
    elif faktor >= 2.5:
        lv = 2
    elif faktor >= 1.8:
        lv = 1
    text = ('%d neue Einträge in CISA KEV in 7 Tagen, Faktor %.2f gegen Wochenmedian %.0f '
            '(Katalog %d Einträge, zuletzt ergänzt %s).'
            % (neu7, faktor, bez, d.get('count', 0), letzte))
    return dict(level=lv, wert='%d neu/7d' % neu7, text=text, basis='kev_7d', basis_wert=neu7,
                url='https://www.cisa.gov/known-exploited-vulnerabilities-catalog')


def q_github_status():
    d = json.loads(hole('https://www.githubstatus.com/api/v2/status.json', 20))
    ind = (d.get('status') or {}).get('indicator', 'none')
    besch = (d.get('status') or {}).get('description', '')
    lv = {'none': 0, 'minor': 1, 'major': 2, 'critical': 3}.get(ind, 0)
    return dict(level=lv, wert=ind, text='GitHub-Status: %s (%s).' % (besch, ind),
                url='https://www.githubstatus.com/')


def q_github_poc():
    tok = github_token()
    if not tok:
        return dict(level=None, wert='ohne Token', status='ohne_token',
                    text='GitHub-Suche ohne Token nicht abfragbar (Zweitinstanz).', labor=True)
    wenn = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime('%Y-%m-%d')
    url = ('https://api.github.com/search/repositories?q=CVE+in:name,description,readme+created:>'
           + wenn + '&per_page=1')
    d = json.loads(hole(url, 25, {'Accept': 'application/vnd.github+json',
                                  'Authorization': 'token ' + tok}))
    n = d.get('total_count')
    if n is None:
        raise RuntimeError(str(d)[:120])
    med, anzahl, wie = bezug('github_cve')
    text = '%d neue GitHub-Repos mit CVE-Bezug in 24 h' % n
    if med:
        text += ', Faktor %.2f gegen Bezug %.0f (%s)' % (n / med, med, wie)
    text += ' (Labor-Signal für Angriffsaktivität).'
    return dict(level=None, wert='%d neu/24h' % n, text=text,
                url='https://github.com/search?q=CVE+created%3A%3E' + wenn + '&type=repositories',
                labor=True, basis='github_cve', basis_wert=n)


def q_epss():
    d = json.loads(hole('https://api.first.org/data/v1/epss?epss=0.9&days=1&limit=1', 30))
    total = d.get('total')
    if total is None:
        raise RuntimeError(str(d)[:120])
    med, anzahl, wie = bezug('epss_hoch')
    faktor = (total / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 1.6, 2.4, 3.5)
    text = ('EPSS (FIRST): %d CVEs mit Ausnutzungswahrscheinlichkeit ab 90 %% '
            '(Tageswert vom %s)' % (total, d.get('version', ' ')))
    text = ('EPSS (FIRST): %d CVEs mit Ausnutzungswahrscheinlichkeit ab 90 Prozent'
            % total)
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.0f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += '. Vorlauf: CISA KEV bestätigt Ausnutzung erst danach.'
    return dict(level=lv, wert='%d ab 90%%' % total, text=text,
                url='https://www.first.org/epss/', basis='epss_hoch', basis_wert=total)


def q_wikimedia():
    artikel = ['Stromausfall', 'Krieg', 'Jodtabletten', 'Notstand', 'Blackout',
               'Cyberangriff', 'Katastrophe', 'Notvorrat']
    ende = datetime.date.today()
    start = ende - datetime.timedelta(days=9)
    summe_heute = 0
    summe_basis = 0.0
    for a in artikel:
        u = ('https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/de.wikipedia/'
             'all-access/user/%s/daily/%s/%s' % (a, start.strftime('%Y%m%d'), ende.strftime('%Y%m%d')))
        try:
            d = json.loads(hole(u, 20))
        except Exception:
            continue
        werte = [(i['timestamp'], i['views']) for i in d.get('items', [])]
        if len(werte) < 3:
            continue
        summe_heute += werte[-2][1]
        summe_basis += statistics.median([w for _, w in werte[:-2]])
    if summe_basis <= 0:
        raise RuntimeError('keine Seitenaufrufe')
    faktor = summe_heute / summe_basis
    lv = 0
    if faktor >= 12:
        lv = 2
    elif faktor >= 6:
        lv = 1
    text = ('Wikipedia-Aufrufe (8 Krisenartikel, de): %d am letzten Tag, Faktor %.1f gegen '
            'die Vorwochentage' % (summe_heute, faktor))
    text += ' — Bevölkerungsreaktion, Vorlauf vor Medien und Behörden.' if lv else '.'
    return dict(level=lv, wert='Faktor %.1f' % faktor, text=text,
                url='https://pageviews.wmcloud.org/?project=de.wikipedia.org&pages=Krieg|Stromausfall')


def q_maerkte():
    kennz = {'CL=F': 'Öl (WTI)', 'GC=F': 'Gold', '^VIX': 'VIX'}
    teile = []
    max_oi = 0.0
    max_gold = 0.0
    vix = None
    for sym, name in kennz.items():
        try:
            u = ('https://query1.finance.yahoo.com/v8/finance/chart/%s?range=5d&interval=1d'
                 % urllib.parse.quote(sym))
            d = json.loads(hole(u, 25, {'User-Agent': 'Mozilla/5.0'}))
            r = ((d.get('chart') or {}).get('result') or [None])[0]
            if not r:
                continue
            meta = r.get('meta') or {}
            preis = meta.get('regularMarketPrice')
            vor = meta.get('chartPreviousClose') or meta.get('previousClose')
            if not preis or not vor:
                cl = ((r.get('indicators') or {}).get('quote') or [{}])[0].get('close') or []
                cl = [c for c in cl if c]
                if len(cl) >= 2:
                    preis, vor = cl[-1], cl[-2]
            if not preis or not vor:
                continue
            proz = (preis / vor - 1) * 100
            if sym == '^VIX':
                teile.append('%s %.1f (%+.1f Pkt.)' % (name, preis, preis - vor))
                vix = (preis, preis - vor)
            else:
                teile.append('%s %.1f (%.1f %%)' % (name, preis, proz))
                if sym == 'CL=F':
                    max_oi = max(max_oi, abs(proz))
                elif sym == 'GC=F':
                    max_gold = max(max_gold, abs(proz))
        except Exception as e:
            teile.append('%s n/a (%s)' % (name, type(e).__name__))
    if not teile:
        raise RuntimeError('keine Kursdaten')
    lv = 0
    if max_oi >= 4 or max_gold >= 3 or (vix and vix[1] >= 4):
        lv = 1
    if max_oi >= 7 or max_gold >= 5 or (vix and vix[1] >= 7):
        lv = 2
    if max_oi >= 12:
        lv = 3
    text = 'Märkte (Tagesveränderung): ' + '; '.join(teile) + '.'
    if lv:
        text += ' Warnsignal: Märkte preisen ein Ereignis ein (Vorlauf Stunden bis Tage).'
    return dict(level=lv, wert='Öl %.1f%%' % max_oi, text=text,
                url='https://finance.yahoo.com/quote/CL=F/')


def q_polymarket():
    d = json.loads(hole('https://gamma-api.polymarket.com/markets?limit=100&closed=false'
                        '&order=volumeNum&ascending=false', 30))
    muster = re.compile(r'\b(war|invade|invasion|nuclear|coup|missile|cyber|blockade|'
                        r'nato|mobiliz|troops|strike on|attack on|conflict)\b', re.I)
    summe = 0.0
    treffer = []
    for m in d:
        frage = (m.get('question') or '')
        if not muster.search(frage):
            continue
        try:
            preise = json.loads(m.get('outcomePrices') or '[]')
            p = float(preise[0])
        except Exception:
            continue
        summe += p
        treffer.append((p, m.get('question')))
    treffer.sort(reverse=True)
    med, anzahl, wie = bezug('pm_esk')
    faktor = (summe / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 1.25, 1.6, 2.2)
    text = 'Polymarket: %d Eskalationsmärkte, Summe Ja-Wahrscheinlichkeit %.2f' % (len(treffer), summe)
    if treffer:
        text += ' (größte: %s %.1f %%)' % (treffer[0][1][:50], treffer[0][0] * 100)
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.2f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += '.'
    return dict(level=lv, wert='%.2f' % summe, text=text,
                url='https://polymarket.com/markets?_q=war', basis='pm_esk', basis_wert=summe)


def nina_details(ids):
    """CAP-Details je Warnung: Liefert areaDesc-Text (Ortsnamen) je id."""
    def eins(wid):
        try:
            d = json.loads(hole('https://warnung.bund.de/api31/warnings/%s.json' % wid, 15))
            teile = []
            for inf in d.get('info', []) or []:
                for a in inf.get('area', []) or []:
                    teile.append((a.get('areaDesc') or ''))
            return wid, ' '.join(teile).lower()
        except Exception:
            return wid, ''
    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(eins, ids))


def q_nina_mowas():
    d = json.loads(hole('https://warnung.bund.de/api31/mowas/mapData.json', 20))
    sev = [x.get('severity', '') for x in d if isinstance(x, dict)]
    ext, sev2, mod, mino = (sev.count('Extreme'), sev.count('Severe'),
                             sev.count('Moderate'), sev.count('Minor'))
    hoch = [x for x in d if isinstance(x, dict) and x.get('severity') in ('Moderate', 'Severe', 'Extreme')]
    det = nina_details([x['id'] for x in hoch]) if hoch else {}
    lokal = [x for x in hoch
             if any(u in (det.get(x.get('id'), '') or '') for u in UMKREIS)]
    l_ext = sum(1 for x in lokal if x.get('severity') == 'Extreme')
    l_sev = sum(1 for x in lokal if x.get('severity') == 'Severe')
    l_mod = sum(1 for x in lokal if x.get('severity') == 'Moderate')
    lv = 0
    if l_ext >= 1:
        lv = 3
    elif l_sev >= 1:
        lv = 2
    elif l_mod >= 1:
        lv = 1
    text = ('BBK/NINA MOWAS: bundesweit %d aktiv (extrem %d, schwer %d, mittel %d, gering %d); '
            'im Umkreis Hamburg %d: extrem %d, schwer %d, mittel %d.'
            % (len(d), ext, sev2, mod, mino, len(lokal), l_ext, l_sev, l_mod))
    return dict(level=lv, wert='lokal %d / gesamt %d' % (len(lokal), len(d)), text=text,
                url='https://warnung.bund.de/')


def q_nina_dwd():
    d = json.loads(hole('https://warnung.bund.de/api31/dwd/mapData.json', 20))
    sev = [x.get('severity', '') for x in d if isinstance(x, dict)]
    ext, sev2 = sev.count('Extreme'), sev.count('Severe')
    hoch = [x for x in d if isinstance(x, dict) and x.get('severity') in ('Severe', 'Extreme')]
    det = nina_details([x['id'] for x in hoch]) if hoch else {}
    lokal = [x for x in hoch if any(u in (det.get(x.get('id'), '') or '') for u in UMKREIS)]
    l_ext = sum(1 for x in lokal if x.get('severity') == 'Extreme')
    l_sev = sum(1 for x in lokal if x.get('severity') == 'Severe')
    lv = 0
    if l_ext >= 1 or l_sev >= 3:
        lv = 2
    elif l_sev >= 1:
        lv = 1
    text = ('DWD-Wetterwarnungen über NINA: bundesweit %d aktiv (extrem %d, schwer %d); '
            'im Umkreis Hamburg %d (extrem %d, schwer %d).'
            % (len(d), ext, sev2, len(lokal), l_ext, l_sev))
    return dict(level=lv, wert='lokal %d / gesamt %d' % (len(lokal), len(d)), text=text,
                url='https://warnung.bund.de/')


def q_gegenstelle():
    if not OTHER_HEALTH:
        return dict(level=0, wert='nicht konfiguriert',
                    text='Gegeninstanz nicht konfiguriert (LAGEWARN_OTHER).')
    basis = OTHER_HEALTH.rstrip('/')
    d = json.loads(hole(basis + '/health', 8))
    if not d.get('ok'):
        raise RuntimeError('kein ok')
    stufe = None
    try:
        lage = json.loads(hole(basis + '/api/lage', 10))
        stufe = lage.get('stufe')
    except Exception:
        lage = {}
    text = 'Zweitinstanz antwortet'
    if stufe is not None:
        text += ', meldet Stufe %s (%s)' % (stufe, lage.get('stufe_text', ''))
        if lage.get('blind'):
            text += '; dort blind: ' + ', '.join(lage.get('blind'))
    text += '.'
    return dict(level=0, wert='ok', text=text, url='')


def q_usgs():
    d = json.loads(hole('https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_day.geojson', 20))
    feats = d.get('features', [])
    geo = []
    for f in feats[:20]:
        p = f.get('properties') or {}
        c = (f.get('geometry') or {}).get('coordinates') or [0, 0]
        if p.get('mag'):
            geo.append(dict(typ='beben', lat=c[1], lon=c[0],
                            titel='M%s %s' % (p.get('mag'), (p.get('place') or '')[:60]),
                            url=p.get('url') or 'https://earthquake.usgs.gov/earthquakes/map/'))
    if not feats:
        return dict(level=0, wert='0', geo=geo,
                    text='USGS: keine bedeutenden Erdbeben in den letzten 24 h.',
                    url='https://earthquake.usgs.gov/earthquakes/map/')
    m = max(f['properties'].get('mag') or 0 for f in feats)
    ort = max(feats, key=lambda f: f['properties'].get('mag') or 0)['properties'].get('place', '')
    lv = 0 if m < 5 else (1 if m < 6 else (2 if m < 7 else (3 if m < 8 else 4)))
    text = 'USGS: starkes Erdbeben M%s, %s.' % (m, ort)
    return dict(level=lv, wert='M%s' % m, text=text[:250], geo=geo,
                url='https://earthquake.usgs.gov/earthquakes/map/')


def q_bfs_odl():
    url = ('https://www.imis.bfs.de/ogc/opendata/ows?service=WFS&version=1.1.0&request=GetFeature'
           '&typename=opendata:odlinfo_odl_1h_latest&outputFormat=application/json')
    d = json.loads(hole(url, 40))
    werte = [f['properties'].get('value') for f in d.get('features', [])]
    werte = [w for w in werte if isinstance(w, (int, float)) and w > 0]
    if not werte:
        raise RuntimeError('keine Messwerte')
    med = statistics.median(werte)
    mx = max(werte)
    lv = 0 if mx < 0.5 else (1 if mx < 1 else (2 if mx < 3 else (3 if mx < 10 else 4)))
    text = ('BfS-Ortsdosisleistung: %d Messstellen, Median %.3f µSv/h, Maximum %.2f µSv/h.'
            % (len(werte), med, mx))
    return dict(level=lv, wert='max %.2f µSv/h' % mx, text=text, url='https://odlinfo.bfs.de/')


def q_gdelt():
    roh = hole('https://data.gdeltproject.org/gdeltv2/lastupdate.txt', 20).decode('utf-8', 'replace')
    datei = None
    for zeile in roh.splitlines():
        teile = zeile.split()
        if teile and teile[-1].endswith('.export.CSV.zip'):
            datei = teile[-1]
    if not datei:
        raise RuntimeError('keine Exportdatei in lastupdate.txt')
    kennung = datei.rsplit('/', 1)[-1]
    c = db()
    alt = c.execute('SELECT wert FROM roh WHERE name=?', ('gdelt',)).fetchone()
    z = None
    if alt and alt[0] == kennung:
        try:
            z = json.loads(c.execute('SELECT wert FROM roh WHERE name=?', ('gdelt_zahlen',)).fetchone()[0])
            if 'zahlen' not in z or 'roh' not in z['zahlen'] or 'entdoppelt' not in z['zahlen']:
                z = None
        except Exception:
            z = None
    if z:
        w = z['zahlen']
        geo = z.get('geo', [])
    else:
        roh_zip = hole(datei, 60)
        zz = zipfile.ZipFile(io.BytesIO(roh_zip))
        # Erst nach URL entdoppeln: GDELT fuehrt denselben Artikel mehrfach in
        # verschiedenen Ereigniszeilen (Beispiel gesehen: 40 + 20 + 20 + 20 = 100
        # Nennungen fuer ein und denselben Text). Gezaehlt wird je URL der hoechste Wert.
        pro_url = {}
        for zeile in zz.read(zz.namelist()[0]).decode('utf-8', 'replace').splitlines():
            f = zeile.split('\t')
            if len(f) > 57 and f[29] == '4':
                try:
                    n = float(f[31])
                    lat, lon = float(f[56]), float(f[57])
                except ValueError:
                    continue
                url = (f[60] if len(f) > 60 else '')[:200]
                schluessel = url or ('id:' + f[0])
                alt = pro_url.get(schluessel)
                if alt is None or n > alt[0]:
                    titel = (f[60] if len(f) > 60 else '')[:90]
                    pro_url[schluessel] = (n, f[53][:2], lat, lon, titel)
        konflikt = len(pro_url)
        gewicht = sum(v[0] for v in pro_url.values())
        je_land = {}
        for n, cc, lat, lon, titel in pro_url.values():
            je_land[cc] = je_land.get(cc, 0.0) + n
        treffer = [(v[0], v[2], v[3], v[4]) for v in pro_url.values()
                   if 0 < abs(v[2]) < 90 and 0 < abs(v[3]) < 180]
        treffer.sort(reverse=True)
        geo = [dict(typ='konflikt', lat=t[1], lon=t[2], titel=t[3],
                    url=t[3] if t[3].startswith('http') else '') for t in treffer[:25]]
        deckel = 0.25 * gewicht
        bereinigt = sum(min(x, deckel) for x in je_land.values()) if je_land else gewicht
        spitze = max(je_land.items(), key=lambda kv: kv[1]) if je_land else ('', 0)
        w = {'konflikt': konflikt, 'gewicht': bereinigt, 'roh': gewicht, 'entdoppelt': 1,
             'spitze': spitze[0], 'anteil': round(spitze[1] / gewicht, 2) if gewicht else 0,
             'datei': kennung}
        c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                  ('gdelt', time.time(), kennung))
        c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                  ('gdelt_zahlen', time.time(), json.dumps({'zahlen': w, 'geo': geo})))
        c.commit()
    c.close()
    med, anzahl, wie = bezug('gdelt_url')
    gew = w['gewicht']
    verhaeltnis = (gew / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(verhaeltnis, 1.5, 2.5, 4.0)
    text = ('GDELT-Konfliktereignisse (Material Conflict, je URL entdoppelt), bereinigtes Gewicht: %.0f '
            '(roh %.0f, groesstes Land %s mit %.0f %%, gedeckelt auf 25 %%)'
            % (gew, w.get('roh', gew), w.get('spitze', '-'), w.get('anteil', 0) * 100))
    if verhaeltnis is not None:
        text += ', Faktor %.1f gegen Bezug %.0f (%s, %d Werte)' % (verhaeltnis, med, wie, anzahl)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += ' (%d Ereignisse im 15-Minuten-Export).' % w['konflikt']
    return dict(level=lv, wert='%.0f' % gew, text=text, geo=geo,
                url='https://www.gdeltproject.org/', basis='gdelt_url', basis_wert=gew)


def q_opensky():
    """Luftraumdichte über Deutschland: adsb.lol (offen, ohne Quote).

    Fallback: OpenSky (anonym nur 400 Credits/Tag — deshalb nicht als
    Dauerquelle geeignet, sondern nur als Ersatz, wenn adsb.lol schweigt).
    """
    basisname = 'luftraum'
    punkte = [(54.0, 10.0), (51.2, 10.5), (48.4, 11.0)]
    sehens = {}
    try:
        for lat, lon in punkte:
            u = 'https://api.adsb.lol/v2/point/%s/%s/250' % (lat, lon)
            d = json.loads(hole(u, 20))
            for a in d.get('ac', []) or []:
                if a.get('lat') is not None and a.get('lon') is not None:
                    sehens[a.get('hex')] = a
    except Exception:
        sehens = {}
    if not sehens:
        # Ersatzweg: OpenSky (anonym, knapp)
        url = ('https://opensky-network.org/api/states/all?lamin=47.0&lomin=5.0&lamax=55.5&lomax=15.0')
        d = json.loads(hole(url, 35))
        staaten = d.get('states') or []
        in_der_luft = [x for x in staaten if not x[8]]
        n = len(in_der_luft)
        geo = []
        for x in in_der_luft[:40]:
            try:
                geo.append(dict(typ='flug', lat=float(x[6]), lon=float(x[5]),
                                titel=(x[1] or '').strip()[:12], url=''))
            except (TypeError, ValueError):
                pass
        quelle = 'OpenSky (Ersatz)'
    else:
        drin = [a for a in sehens.values()
                if 47.0 <= a.get('lat', 0) <= 55.5 and 5.0 <= a.get('lon', 0) <= 15.0]
        n = len(drin)
        drin.sort(key=lambda a: -(a.get('gs') or 0))
        geo = [dict(typ='flug', lat=a['lat'], lon=a['lon'],
                    titel=(a.get('flight') or '').strip()[:12], url='') for a in drin[:40]]
        quelle = 'adsb.lol'
    med, anzahl, wie = bezug(basisname)
    verhaeltnis = (n / med) if med else None
    lv = None
    text = '%d Flugzeuge in der Luft über Deutschland (%s)' % (n, quelle)
    if verhaeltnis is not None:
        text += ', Faktor %.2f gegen Bezug %.0f (%s)' % (verhaeltnis, med, wie)
        lv = 0
        if verhaeltnis < 0.5:
            lv = 2
        elif verhaeltnis > 2.0:
            lv = 1
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += ' (Labor: Luftraumdichte).'
    return dict(level=lv, wert=str(n), text=text, url='https://globe.adsb.lol/?lat=50&lon=10&zoom=5',
                labor=True, basis=basisname, basis_wert=n, geo=geo)


def q_netzfrequenz():
    if os.environ.get('LAGEWARN_NETZFREQ', '1') == '0':
        return dict(level=None, wert='aus', status='ohne_konfig',
                    text='Netzfrequenz nur auf der Hauptinstanz abgefragt (hier abgeschaltet).')
    c = db()
    roh = c.execute('SELECT ts, wert FROM roh WHERE name=?', ('netzfreq',)).fetchone()
    c.close()
    if roh and time.time() - roh[0] < 1800:
        f = float(roh[1])
        alter = int(time.time() - roh[0])
    else:
        raw = None
        letzter = None
        for versuch in range(2):
            try:
                raw = hole('https://api.energy-charts.info/frequency', 45)
                break
            except Exception as ex:
                letzter = ex
                time.sleep(4)
        if raw is None:
            raise letzter
        d = json.loads(raw)
        daten = d.get('data') or []
        if not daten:
            raise RuntimeError('leere Antwort')
        f = float(daten[-1])
        letzte_ts = (d.get('unix_seconds') or [0])[-1]
        c = db()
        c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                  ('netzfreq', time.time(), str(f)))
        c.commit()
        c.close()
        alter = 0
    lv = 0
    if f < 49.0 or f > 51.0:
        lv = 4
    elif f < 49.5 or f > 50.5:
        lv = 2
    elif f < 49.8 or f > 50.2:
        lv = 1
    text = 'Netzfrequenz (Synchrongebiet Kontinentaleuropa, Fraunhofer ISE Freiburg): %.3f Hz' % f
    if alter:
        text += ' (Abruf vor %d min)' % (alter // 60)
    text += '. Normalband 49,8 bis 50,2 Hz.'
    return dict(level=lv, wert='%.3f Hz' % f, text=text,
                url='https://www.energy-charts.info/charts/frequency/chart.htm?l=de')


def q_ioda():
    jetzt = int(time.time())
    url = ('https://api.ioda.inetintel.cc.gatech.edu/v2/outages/summary?from=%d&until=%d&limit=200'
           % (jetzt - 3600, jetzt))
    d = json.loads(hole(url, 40))
    daten = d.get('data') or []
    entitaeten = len([x for x in daten if (x.get('event_cnt') or 0) > 0])
    ereignisse = sum(int(x.get('event_cnt') or 0) for x in daten)
    med, anzahl, wie = bezug('ioda')
    faktor = (ereignisse / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 2.0, 3.0, 5.0)
    text = ('IODA (Georgia Tech): %d Entitäten mit Ausfallereignis in der letzten Stunde, '
            '%d Ereignisse' % (entitaeten, ereignisse))
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.0f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += '.'
    return dict(level=lv, wert='%d Ent.' % entitaeten, text=text,
                url='https://ioda.inetintel.cc.gatech.edu/', basis='ioda', basis_wert=ereignisse)


def q_cf_radar():
    try:
        tok = open(CF_TOKEN_DATEI, encoding='utf-8').read().strip()
    except OSError:
        tok = ''
    if not tok:
        return dict(level=None, wert='ohne Token', status='ohne_token',
                    text='Cloudflare Radar ohne API-Token nicht abfragbar.')
    d = json.loads(hole('https://api.cloudflare.com/client/v4/radar/traffic_anomalies?dateRange=1d&limit=50',
                        30, {'Authorization': 'Bearer ' + tok}))
    if not d.get('success'):
        raise RuntimeError('Radar: %s' % str(d.get('errors'))[:120])
    anom = (d.get('result') or {}).get('trafficAnomalies') or []
    verifiziert = [a for a in anom if (a.get('status') or '').upper() == 'VERIFIED']
    n = len(verifiziert)
    med, anzahl, wie = bezug('cf_verified')
    faktor = (n / med) if med else None
    lv = faktor_zu_stufe(faktor, 1.6, 2.5, 4.0)
    text = ('Cloudflare Radar: %d bestätigte Verkehrsanomalien in 24 h (%d gemeldet)'
            % (n, len(anom)))
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.1f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += '.'
    return dict(level=lv, wert='%d best.' % n, text=text,
                url='https://radar.cloudflare.com/traffic/anomalies',
                basis='cf_verified', basis_wert=n)


TG_KANAELE = ('ukrpravda_news', 'uniannet', 'war_monitor',
              'Osint613', 'PressTV', 'IsraelWarRoom')


def q_telegram():
    """Telegram-Krisenkanaele (oeffentliche Vorschau t.me/s, ohne Login).

    Gezaehlt: Beitraege der letzten 60 Minuten und solche mit Krisenstichwort.
    Vergleich gegen die gleiche Tagesstunde; bis Basis da ist "lernt noch".
    """
    jetzt = time.time()
    muster = re.compile(r'(?i)(атак|обстріл|ракет|дрон|вибух|тривог|attack|strike|missile|'
                        r'drone|explosion|emergency|nato|angriff|rakete|evakuier)')
    posts = 0
    treffer = 0
    je_kanal = []
    for ch in TG_KANAELE:
        try:
            t = hole('https://t.me/s/' + ch, 20).decode('utf-8', 'replace')
        except Exception:
            continue
        bloecke = t.split('tgme_widget_message_wrap')[1:]
        n = 0
        for b in bloecke:
            m = re.search(r'<time datetime="([^"]+)"', b)
            if not m:
                continue
            try:
                ts = datetime.datetime.fromisoformat(m.group(1).replace('Z', '+00:00')).timestamp()
            except Exception:
                continue
            if jetzt - ts > 3600:
                continue
            n += 1
            d = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
            txt = re.sub(r'<[^>]+>', ' ', d.group(1)) if d else ''
            if muster.search(txt):
                treffer += 1
        posts += n
        je_kanal.append('%s %d' % (ch, n))
    if not je_kanal:
        raise RuntimeError('keine Kanalantwort')
    med, anzahl, wie = bezug('tg_posts')
    faktor = (posts / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 1.6, 2.5, 4.0)
    if treffer >= 12:
        lv = max(lv, 2)
    elif treffer >= 6:
        lv = max(lv, 1)
    text = ('Telegram (%s): %d Beiträge in 60 min, davon %d mit Krisenstichwort'
            % (', '.join(je_kanal), posts, treffer))
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.0f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += ' (Labor: soziales Frühwarnsignal, noch nicht als Alarmquelle freigegeben).'
    return dict(level=lv, wert='%d/60min' % posts, text=text,
                url='https://t.me/s/ukrpravda_news', labor=True,
                basis='tg_posts', basis_wert=posts)


NACHRICHTEN_FEEDS = (
    ('Tagesschau', 'https://www.tagesschau.de/xml/rss2/'),
    ('BBC World', 'https://feeds.bbci.co.uk/news/world/rss.xml'),
    ('Sky News', 'https://feeds.skynews.com/feeds/rss/world.xml'),
    ('Bild', 'https://www.bild.de/rss-feeds/rss-16725492,feed=news.bild.html'),
)

KRIEGSWORTE = re.compile(r'(?i)(krieg|angriff|angriffe|rakete|raketen|explosion|anschlag|notstand|'
                         r'katastrophe|cyberangriff|evakuier|tote|todesopfer|opfer|strike|strikes|'
                         r'attack|attacks|missile|missiles|explosion|emergency|evacuat|killed|war\b|invasion)')


def q_nachrichten():
    """Schlagzeilen aus Tagesschau, BBC World, Sky News und Bild (RSS, ohne Schluessel).

    Ein Durchgang: alle Titel der letzten 6 Stunden sammeln; zaehlen, welche ein
    Krisenstichwort tragen und welche Konflikt-Entitaet (Iran, Israel, ...) am
    haeufigsten vorkommt. Redaktionelle Quelle, langsamer als Telegram.
    """
    jetzt = time.time()
    titel = []
    erreichbar = 0
    for name, u in NACHRICHTEN_FEEDS:
        try:
            root = ET.fromstring(hole(u, 20))
            erreichbar += 1
        except Exception:
            continue
        for it in root.iter('item'):
            t = (it.findtext('title') or '').strip()
            d = it.findtext('pubDate') or ''
            try:
                ts = email.utils.parsedate_to_datetime(d).timestamp()
            except Exception:
                continue
            if jetzt - ts <= 6 * 3600:
                titel.append(t)
    if erreichbar == 0:
        raise RuntimeError('kein Feed erreichbar')
    alle = len(titel)
    hits = 0
    beispiel = ''
    for t in titel:
        if KRIEGSWORTE.search(t):
            hits += 1
            if not beispiel:
                beispiel = t[:110]
    entitaeten = ('Iran', 'Israel', 'USA', 'Trump', 'Ukraine', 'Russland', 'China', 'Taiwan',
                  'NATO', 'Hamas', 'Hisbollah', 'Libanon', 'Gaza', 'Syrien', 'Nordkorea',
                  'Venezuela', 'Saudi', 'Deutschland')
    zaehler = {}
    for en in entitaeten:
        zaehler[en] = sum(1 for t in titel if en.lower() in t.lower())
    thema, thema_n = max(zaehler.items(), key=lambda kv: kv[1])
    if thema_n == 0:
        thema = ''

    med, anzahl, wie = bezug('rss_treffer')
    faktor = (hits / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 2.0, 3.0, 5.0)
    if hits >= 6:
        lv = max(lv, 1)
    if hits >= 12:
        lv = max(lv, 2)
    if hits >= 20:
        lv = max(lv, 3)
    text = ('Nachrichten (Tagesschau, BBC, Sky, Bild; letzte 6 h): %d von %d Schlagzeilen '
            'mit Krisenstichwort' % (hits, alle))
    if thema:
        text += '; Thema: %s (%d Titel)' % (thema, thema_n)
    if beispiel:
        text += ', z. B. „%s“' % beispiel
    if faktor is not None:
        text += '; Faktor %.2f gegen Bezug %.0f (%s)' % (faktor, med, wie)
    else:
        text += '; Bezug lernt noch (%d Werte)' % anzahl
    text += '.'
    wert = '%d Treffer' % hits
    if thema:
        wert += ' · %s' % thema
    return dict(level=lv, wert=wert, text=text,
                url='https://www.tagesschau.de/', basis='rss_treffer', basis_wert=hits)


def q_truth():
    """Truth Social von Trump ueber das oeffentliche Archiv trumpstruth.org (RSS).

    Gezaehlt: Beitraege der letzten 6 Stunden und solche mit Krisenstichwort.
    direct (truthsocial.com) blockt Serverzugriffe (403), das Archiv nicht.
    """
    jetzt = time.time()
    muster = re.compile(r'(?i)(strike|strikes|struck|killed|dead\b|war\b|attack|missile|nuclear|'
                        r'military|troops|invasion|bomb|explosion|assassination|emergency)')
    try:
        root = ET.fromstring(hole('https://trumpstruth.org/feed', 25))
    except Exception as e:
        raise e
    posts = 0
    treffer = 0
    neueste = ''
    for it in root.iter('item'):
        d = it.findtext('pubDate') or ''
        try:
            ts = email.utils.parsedate_to_datetime(d).timestamp()
        except Exception:
            continue
        if jetzt - ts > 6 * 3600:
            continue
        posts += 1
        txt = ((it.findtext('title') or '') + ' ' + (it.findtext('description') or ''))
        txt = re.sub(r'<[^>]+>', ' ', txt)
        if muster.search(txt):
            treffer += 1
            neueste = re.sub(r'\s+', ' ', txt).strip()[:120]
    med, anzahl, wie = bezug('truth_posts')
    faktor = (posts / med) if (med and med > 0) else None
    lv = faktor_zu_stufe(faktor, 2.0, 3.0, 5.0)
    if treffer >= 2:
        lv = max(lv, 1)
    if treffer >= 4:
        lv = max(lv, 2)
    text = 'Truth Social (Trump, Archiv): %d Beitraege in 6 h, davon %d mit Krisenstichwort' % (posts, treffer)
    if treffer:
        text += ' (z. B. „%s")' % neueste
    if faktor is not None:
        text += ', Faktor %.2f gegen Bezug %.1f (%s)' % (faktor, med, wie)
    else:
        text += ' — Bezug lernt noch (%d Werte)' % anzahl
    text += ' (Labor: Direktaussagen, hoher Rauschanteil).'
    return dict(level=lv, wert='%d Beitr.' % posts, text=text,
                url='https://trumpstruth.org/', labor=True, basis='truth_posts', basis_wert=posts)


PEGEL_STATIONEN = (
    ('Hamburg St. Pauli', 'd488c5cc-4de9-4631-8ce1-0db0e700b546'),
    ('Hamburg-Harburg', '706e5110-c5e2-4915-9989-c071fcb492ec'),
)


def q_pegel():
    """Elbe-Pegel Hamburg (WSV PEGELONLINE, offen): Tide und 7-Tage-Maximum.

    Nur Labor: Tide ist normal; auffaellig wird es erst bei Sturmflut. Zeigt den
    lokalen Hochwasser-Blick (Elbe an St. Pauli und Harburg).
    """
    jetzt = time.time()
    teile = []
    werte = []
    for name, uid in PEGEL_STATIONEN:
        d = json.loads(hole('https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations/'
                            '%s/W/measurements.json?start=P7D' % uid, 25))
        if not d:
            continue
        cur = float(d[-1]['value'])
        mx = max(float(x['value']) for x in d)
        pct = 100.0 * sum(1 for x in d if float(x['value']) < cur) / len(d)
        teile.append('%s: %.0f cm (7-Tage-Max %.0f, Rang %.0f%%)' % (name, cur, mx, pct))
        werte.append(cur)
    if not werte:
        raise RuntimeError('keine Pegeldaten')
    return dict(level=None, wert='%.0f cm' % werte[0],
                text='Pegel Elbe (PEGELONLINE): ' + '; '.join(teile) + ' (Labor: lokaler Hochwasser-Blick).',
                url='https://www.pegelonline.wsv.de/gast/start', labor=True, status='lab')


def q_pizza():
    return dict(level=None, wert='keine Quelle',
                text=('Pizza-Index: keine freie, belastbare Datenquelle (Google-Maps-Lieferdauer '
                      'nicht maschinell zugänglich, Scraping blockiert). Bleibt Laborplatzhalter, '
                      'kein Signal.'),
                url='https://github.com/Aveygo/PizzaIndex', labor=True, status='labor')


def eigene_urls():
    aus = []
    try:
        for zeile in open(EIGENE_DATEI, encoding='utf-8'):
            z = zeile.strip()
            if z and not z.startswith('#'):
                aus.append(z)
    except OSError:
        pass
    return aus + FREMDZIELE


def q_eigen():
    urls = eigene_urls()

    def pruefe(u):
        try:
            r = urllib.request.Request(u, headers={'User-Agent': UA}, method='HEAD')
            with urllib.request.urlopen(r, timeout=12) as a:
                if a.status >= 400:
                    return u, 'HTTP %d' % a.status
            return u, None
        except urllib.error.HTTPError as e:
            if e.code == 410:
                return u, None
            return u, 'HTTP %d' % e.code
        except Exception as e:
            return u, type(e).__name__

    fehler = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for u, f in ex.map(pruefe, urls):
            if f:
                fehler.append((u, f))
    fremd_fehler = [(u, f) for u, f in fehler if u in FREMDZIELE]
    eigene_fehler = [(u, f) for u, f in fehler if u not in FREMDZIELE]
    dns_fehler = []
    for host in ('kasowski.de', 'google.com', 'cloudflare.com', 'netcup.de'):
        try:
            socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        except Exception:
            dns_fehler.append(host)
    nf = len(eigene_fehler)
    lv = 0 if nf == 0 else (1 if nf == 1 else (2 if nf == 2 else 3))
    if fremd_fehler:
        lv = max(lv, 2)
    if len(dns_fehler) >= 2:
        lv = max(lv, 3)
    elif dns_fehler:
        lv = max(lv, 1)
    eigene_gesamt = len(urls) - len(FREMDZIELE)
    text = 'Eigene Dienste: %d von %d nicht erreichbar' % (nf, eigene_gesamt)
    if eigene_fehler:
        text += ' (' + ', '.join('%s: %s' % (u.split('//')[-1].split('/')[0], f) for u, f in eigene_fehler[:4]) + ')'
    text += '; Fremdziele %s' % ('alle ok' if not fremd_fehler else 'gestört: ' +
                                 ', '.join(u.split('//')[-1].split('/')[0] for u, f in fremd_fehler))
    text += '; DNS %s.' % ('ok' if not dns_fehler else 'gestört: ' + ', '.join(dns_fehler))
    return dict(level=lv, wert='%d/%d' % (len(urls) - len(fehler), len(urls)), text=text,
                url='https://v53970.1blu.de/lagewarn/')


# id, Gruppe, Name, Funktion, Labor?, TTL in Minuten
QUELLEN = [
    ('bsi_wid', 'cyber', 'BSI CERT-Bund Advisories', q_bsi_wid, False, 10),
    ('cert_eu', 'cyber', 'CERT-EU Advisories', q_cert_eu, False, 30),
    ('kev', 'cyber', 'CISA KEV Katalog', q_kev, False, 60),
    ('github_status', 'cyber', 'GitHub Status', q_github_status, False, 5),
    ('github_poc', 'cyber', 'GitHub PoC-Repos (Labor)', q_github_poc, True, 30),
    ('epss', 'cyber', 'EPSS FIRST (Vorlauf)', q_epss, False, 120),
    ('nina_mowas', 'natur', 'BBK NINA MOWAS', q_nina_mowas, False, 5),
    ('nina_dwd', 'natur', 'DWD Wetterwarnungen', q_nina_dwd, False, 10),
    ('usgs', 'natur', 'USGS Erdbeben', q_usgs, False, 10),
    ('bfs_odl', 'natur', 'BfS Ortsdosisleistung', q_bfs_odl, False, 30),
    ('wikimedia', 'natur', 'Wikipedia Krisenartikel', q_wikimedia, False, 10),
    ('gdelt', 'militaer', 'GDELT Konfliktereignisse', q_gdelt, False, 5),
    ('opensky', 'militaer', 'Luftraumdichte Deutschland (Labor)', q_opensky, True, 5),
    ('pizza', 'militaer', 'Pizza-Index (Labor)', q_pizza, True, 60),
    ('maerkte', 'militaer', 'Märkte Öl/Gold/VIX (Vorlauf)', q_maerkte, False, 5),
    ('polymarket', 'militaer', 'Polymarket Eskalation (Vorlauf)', q_polymarket, False, 10),
    ('eigen', 'netz', 'Eigene Dienste, Fremdziele, DNS', q_eigen, False, 2),
    ('telegram', 'militaer', 'Telegram-Krisenkanäle (Labor)', q_telegram, True, 5),
    ('nachrichten', 'militaer', 'Nachrichten-Schlagzeilen (RSS)', q_nachrichten, False, 5),
    ('truth', 'militaer', 'Truth Social Trump (Archiv, Labor)', q_truth, True, 10),
    ('pegel', 'natur', 'Pegel Elbe Hamburg (Labor)', q_pegel, True, 15),
    ('ioda', 'netz', 'IODA Internet-Ausfälle', q_ioda, False, 10),
    ('cf_radar', 'netz', 'Cloudflare Radar Anomalien', q_cf_radar, False, 10),
    ('gegenstelle', 'netz', 'Zweitinstanz (Gegenprobe)', q_gegenstelle, False, 2),
]


def perzentil_stufe(name, wert, tage=30, min_n=120):
    """Selbstkalibrierung: Rang in der eigenen Historie — aber nur bei echter Abweichung.

    Ohne Effektgroesse ist der Rang wertlos: in einer fast konstanten Reihe
    (IODA 203..207, Radar 0..6) ist jede kleine Schwankung das 100. Perzentil.
    Deshalb zaehlt das Perzentil erst ab 1,3x Median; bei Median 0 gar nicht.
    """
    jetzt = time.time()
    c = db()
    try:
        werte = [w for (w,) in c.execute(
            'SELECT wert FROM basiswerte WHERE name=? AND ts>=? AND wert IS NOT NULL',
            (name, jetzt - tage * 86400))]
    finally:
        c.close()
    if len(werte) < min_n:
        return 0, None
    median = statistics.median(werte)
    kleiner = sum(1 for w in werte if w < wert)
    rang = kleiner / len(werte)
    if median <= 0 or wert < 1.3 * median:
        return 0, rang
    if rang >= 0.995:
        return 3, rang
    if rang >= 0.97:
        return 2, rang
    if rang >= 0.90:
        return 1, rang
    return 0, rang


def hole_quelle(qid, gruppe, label, fn, labor_vorgabe, ttl_min):
    zeit = int(time.time())
    c = db()
    try:
        zeile = c.execute('SELECT ts, wert FROM roh WHERE name=?', ('q:' + qid,)).fetchone()
    except Exception:
        zeile = None
    c.close()
    if zeile and ttl_min and zeit - zeile[0] < ttl_min * 60:
        try:
            e = json.loads(zeile[1])
            e['ts'] = zeit
            e['cache'] = True
            return e
        except Exception:
            pass
    try:
        r = fn()
        r.setdefault('labor', labor_vorgabe)
        status = r.get('status')
        if not status:
            status = 'lab' if r.get('level') is None else 'ok'
        e = dict(id=qid, ts=zeit, gruppe=gruppe, label=label,
                 level=r.get('level'), wert=r.get('wert', ''),
                 text=r.get('text', ''), url=r.get('url', ''),
                 status=status, labor=1 if r.get('labor') else 0,
                 basis=r.get('basis') or r.get('basis_name'),
                 basis_wert=r.get('basis_wert'), geo=r.get('geo'), cache=False)
        if e['basis'] and e['basis_wert'] is not None and isinstance(e['level'], (int, float)):
            try:
                pl, rang = perzentil_stufe(e['basis'], float(e['basis_wert']))
                if pl > e['level']:
                    e['level'] = pl
                if rang is not None:
                    e['text'] = (e['text'] or '') + ' Perzentil-Rang: %.1f. Perzentil (30 Tage).' % (rang * 100)
            except Exception:
                pass
        speicher = {k: v for k, v in e.items() if k != 'cache'}
        c = db()
        c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                  ('q:' + qid, zeit, json.dumps(speicher, ensure_ascii=False)))
        c.commit()
        c.close()
        return e
    except Exception as ex:
        # Letzte gute Zwischenkopie: bis 3 Stunden alter Wert wird als "veraltet"
        # gezeigt (Stufe None), erst danach gilt die Quelle als blind.
        try:
            c = db()
            zeile = c.execute('SELECT ts, wert FROM roh WHERE name=?', ('q:' + qid,)).fetchone()
            c.close()
            if zeile:
                alter = zeit - zeile[0]
                alt = json.loads(zeile[1])
                if 0 <= alter <= 3 * 3600 and alt.get('status') in ('ok', 'lab'):
                    st = dict(alt)
                    st['ts'] = zeit
                    st['level'] = None
                    st['status'] = 'veraltet'
                    st['text'] = ('VERALTET (letzter guter Wert vor %d Minuten): %s'
                                  % (alter // 60, alt.get('text', '')))
                    return st
        except Exception:
            pass
        e = dict(id=qid, ts=zeit, gruppe=gruppe, label=label, level=None, wert='',
                 text='Quelle nicht erreichbar: %s' % type(ex).__name__,
                 url='', status='blind', labor=1 if labor_vorgabe else 0,
                 basis=None, basis_wert=None, geo=None, cache=False)
        try:
            # Blind-Ergebnis: schnelle Quellen nach 5 min neu, langsame im Takt (Quote!)
            kurz = (ttl_min or 5) * 60 if (ttl_min or 5) >= 15 else min(300, (ttl_min or 5) * 60)
            c = db()
            c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
                      ('q:' + qid, zeit - (ttl_min or 5) * 60 + kurz, json.dumps(e, ensure_ascii=False)))
            c.commit()
            c.close()
        except Exception:
            pass
        return e


def hysterese(c, name, kandidat, sofort_ab=2):
    zeile = c.execute('SELECT best, up, down FROM zustand WHERE name=?', (name,)).fetchone()
    if not zeile:
        best, up, down = kandidat, 0, 0
    else:
        best, up, down = zeile
    if kandidat > best:
        if kandidat >= sofort_ab:
            best = kandidat          # deutliche Sprünge sofort bestätigen
            up = 0
        else:
            up += 1
            down = 0
            if up >= 2:
                best = kandidat
                up = 0
    elif kandidat < best:
        down += 1
        up = 0
        if down >= 3:
            best = kandidat
            down = 0
    else:
        up = 0
        down = 0
    c.execute('INSERT OR REPLACE INTO zustand(name, best, up, down) VALUES(?,?,?,?)',
              (name, best, up, down))
    return best


def sende_mail(betreff, text):
    if not MAIL or not MAILSENDEN or not MAIL_AN:
        return False
    try:
        r = subprocess.run([sys.executable, MAILSENDEN, '--konto', 'hermes', '--an', MAIL_AN,
                            '--betreff', betreff], input=text, text=True,
                           capture_output=True, timeout=60)
        return r.returncode == 0
    except Exception:
        return False


def main():
    c = db()
    schemaiere(c)
    jetzt = int(time.time())

    aktiv = [q for q in QUELLEN if not (q[0] == 'gegenstelle' and not OTHER_HEALTH)]
    ergebnisse = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        zukunft = [ex.submit(hole_quelle, qid, grp, lab, fn, lb, ttl)
                   for qid, grp, lab, fn, lb, ttl in aktiv]
        for z in zukunft:
            ergebnisse.append(z.result())

    c.execute('DELETE FROM geo')
    for e in ergebnisse:
        c.execute('INSERT OR REPLACE INTO aktuell(id, ts, gruppe, label, level, wert, text, url, status, labor) '
                  'VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (e['id'], e['ts'], e['gruppe'], e['label'], e['level'], e['wert'],
                   e['text'], e['url'], e['status'], e['labor']))
        for g in (e.get('geo') or []):
            c.execute('INSERT INTO geo(ts, typ, lat, lon, titel, url) VALUES(?,?,?,?,?,?)',
                      (jetzt, g.get('typ'), g.get('lat'), g.get('lon'), g.get('titel'), g.get('url') or ''))
        if e.get('basis') and e.get('level') is not None and not e.get('cache'):
            zahl = e.get('basis_wert')
            if zahl is None:
                try:
                    zahl = float(e['wert'].split()[0].split('/')[0])
                except Exception:
                    zahl = None
            if zahl is not None:
                try:
                    c.execute('INSERT OR REPLACE INTO basiswerte(ts, name, wert) VALUES(?,?,?)',
                              (jetzt, e['basis'], float(zahl)))
                except Exception:
                    pass
    c.execute('DELETE FROM basiswerte WHERE ts < ?', (jetzt - 35 * 86400,))
    # Quellen, die nicht mehr in der Liste stehen, auch aus Bestand und Blindliste entfernen
    ids = [e['id'] for e in ergebnisse]
    if ids:
        platz = ','.join('?' * len(ids))
        c.execute('DELETE FROM aktuell WHERE id NOT IN (%s)' % platz, ids)
        c.execute('DELETE FROM blindstart WHERE id NOT IN (%s)' % platz, ids)
        c.execute('DELETE FROM blindmail WHERE id NOT IN (%s)' % platz, ids)

    kandidaten = {}
    fusion = {}
    for gid, _ in GRUPPEN:
        gruppe_ergebnisse = [e for e in ergebnisse
                             if e['gruppe'] == gid and not e['labor']
                             and isinstance(e['level'], (int, float))]
        werte = [e['level'] for e in gruppe_ergebnisse]
        kandidat = max(werte) if werte else 0
        score = sum(LO.get(min(4, max(0, int(e['level']))), 0.0) for e in gruppe_ergebnisse)
        if score >= 4.0:
            kandidat = max(kandidat, 4)
        elif score >= 2.5:
            kandidat = max(kandidat, 3)
        elif score >= 1.25:
            kandidat = max(kandidat, 2)
        kandidaten[gid] = kandidat
        fusion[gid] = round(score, 2)

    try:
        roh_tempo = c.execute('SELECT wert FROM roh WHERE name=?', ('tempo',)).fetchone()
        tempo_alt = json.loads(roh_tempo[0]) if roh_tempo else {}
    except Exception:
        tempo_alt = {}
    tempo = {}
    neu_tempo = {}
    for gid, _ in GRUPPEN:
        reihe = list(tempo_alt.get(gid, []))
        reihe.append(kandidaten[gid])
        reihe = reihe[-12:]
        neu_tempo[gid] = reihe
        tempo[gid] = reihe[-1] - reihe[-4] if len(reihe) >= 4 else 0
    c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
              ('tempo', jetzt, json.dumps(neu_tempo)))
    c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
              ('fusion', jetzt, json.dumps({'gruppen': fusion, 'tempo': tempo})))

    vorher_zeile = c.execute('SELECT best FROM zustand WHERE name=?', ('gesamt',)).fetchone()
    vorher = vorher_zeile[0] if vorher_zeile else 0
    bestaetigt = {gid: hysterese(c, gid, kandidaten[gid]) for gid, _ in GRUPPEN}
    roh_gesamt = max(kandidaten.values()) if kandidaten else 0

    # Nachlauf: war die Gesamtstufe schon einmal >= 2, bleibt sie 12 Stunden
    # mindestens bei 1 ("Beobachten") — der Zustand ueberdauert die erste Welle.
    nachlauf = 0.0
    try:
        zeile = c.execute('SELECT wert FROM roh WHERE name=?', ('nachlauf',)).fetchone()
        if zeile:
            nachlauf = float(zeile[0])
    except Exception:
        nachlauf = 0.0
    if not nachlauf:
        letzter = c.execute('SELECT MAX(ts) FROM alarme WHERE stufe>=2 AND ts>=?',
                            (jetzt - 12 * 3600,)).fetchone()
        if letzter and letzter[0]:
            nachlauf = float(letzter[0])
    if roh_gesamt >= 2:
        nachlauf = jetzt
    elif roh_gesamt < 1 and nachlauf and (jetzt - nachlauf) < 12 * 3600:
        roh_gesamt = 1
    c.execute('INSERT OR REPLACE INTO roh(name, ts, wert) VALUES(?,?,?)',
              ('nachlauf', jetzt, str(nachlauf)))
    gesamt = hysterese(c, 'gesamt', roh_gesamt)

    c.execute('INSERT OR REPLACE INTO verlauf(ts, gesamt, cyber, netz, natur, militaer) VALUES(?,?,?,?,?,?)',
              (jetzt, gesamt, bestaetigt['cyber'], bestaetigt['netz'],
               bestaetigt['natur'], bestaetigt['militaer']))
    c.execute('DELETE FROM verlauf WHERE ts < ?', (jetzt - 90 * 86400,))
    c.commit()

    if gesamt > vorher and gesamt >= 2:
        gruende = [e for e in ergebnisse
                   if not e['labor'] and isinstance(e['level'], (int, float))
                   and e['level'] >= max(1, roh_gesamt - 1)]
        text = '\n'.join('%s (Stufe %s): %s\n%s' % (e['label'], e['level'], e['text'], e['url'])
                         for e in gruende)
        if not text:
            text = 'Mehrere Quellen zusammen (Fusion) ergaben die Stufe.'
        c.execute('INSERT INTO alarme(ts, stufe, gruppe, text) VALUES(?,?,?,?)',
                  (jetzt, gesamt, 'gesamt', text))
        sende_mail('Lagewarn: Stufe %d (%s)' % (gesamt, STUFEN[gesamt]),
                   'Die Warnstufe ist von %d auf %d gestiegen.\n\n%s\n\n'
                   'Anzeige: https://v53970.1blu.de/lagewarn/\n' % (vorher, gesamt, text))
    elif gesamt > vorher:
        bez = [e for e in ergebnisse
               if not e['labor'] and isinstance(e.get('level'), (int, float)) and e['level'] > 0]
        kurz = '; '.join('%s: %s' % (e['label'], e['text'][:160]) for e in bez) or 'Stufe gestiegen'
        c.execute('INSERT INTO alarme(ts, stufe, gruppe, text) VALUES(?,?,?,?)',
                  (jetzt, gesamt, 'gesamt', kurz))

    blinde = [e['id'] for e in ergebnisse if e['status'] == 'blind']
    for e in ergebnisse:
        if e['status'] == 'blind':
            c.execute('INSERT OR IGNORE INTO blindstart(id, ts) VALUES(?,?)', (e['id'], jetzt))
            start = c.execute('SELECT ts FROM blindstart WHERE id=?', (e['id'],)).fetchone()
            gemeldet = c.execute('SELECT ts FROM blindmail WHERE id=?', (e['id'],)).fetchone()
            if start and jetzt - start[0] >= 3600 and (not gemeldet or jetzt - gemeldet[0] > 12 * 3600):
                c.execute('INSERT OR REPLACE INTO blindmail(id, ts) VALUES(?,?)', (e['id'], jetzt))
                sende_mail('Lagewarn: Quelle blind — %s' % e['label'],
                           'Die Quelle %s antwortet seit %d Minuten nicht.\nLetzter Fehler: %s\n\n'
                           'Damit fehlt ein Teil der Lage. Anzeige: https://v53970.1blu.de/lagewarn/\n'
                           % (e['label'], (jetzt - start[0]) // 60, e['text']))
        else:
            c.execute('DELETE FROM blindstart WHERE id=?', (e['id'],))
            c.execute('DELETE FROM blindmail WHERE id=?', (e['id'],))
    c.commit()
    c.close()

    print('%s Stufe %d (%s) | Kandidaten: %s | fusion: %s | tempo: %s | blind: %s' % (
        datetime.datetime.now().strftime('%H:%M:%S'), gesamt, STUFEN[gesamt],
        kandidaten, fusion, tempo, blinde))
    for e in ergebnisse:
        print('  %-13s %s%s  %s' % (e['id'], e['level'] if e['level'] is not None else '-',
                                     '*' if e.get('cache') else ' ', e['text'][:100]))


if __name__ == '__main__':
    main()