# Lagewarn — early-warning dashboard with a 0–4 alert scale

**Combine open sources, condense them into one scale, push it to your phone before it is too late.**

Lagewarn is a small self-hosted crisis monitor: a Python service with **no dependencies
beyond the standard library**, a web page, and a tiny Android app. It polls **23 open
sources** (authorities, network, nature, military and market signals), reduces them to
**four domains** and one **overall alert level from 0 (calm) to 4 (critical)**, explains
every assessment with a reason and a source link, and delivers changes **within seconds**
over Server-Sent Events — including an alarm when the connection itself goes silent.

![Lagewarn dashboard](docs/screenshot.png)

**English** · [Deutsch](README.md)

## What it is — and what it is not

Lagewarn is **not a prediction model** and does not promise attacks. It is a
**situational picture with a scale**: it measures how far publicly available signals in
cyber, network, nature and military/world affairs deviate from their own baseline, and
how fast they change. In practice this yields **minutes to hours** of lead time for
infrastructure and market events, occasionally **12–72 hours** for developing situations.

Stated limits:
- Without network, power and a server the app is silent too — therefore it has the
  **silence alarm**: when the server stops answering, the phone alerts by itself
  (“warning chain interrupted”).
- Authority feeds (BSI, CERT-EU, CISA) lag days behind; fast signals come from network
  data, GDELT, markets and your own probes.
- Lab sources (badge `LABOR`) are displayed but never trigger an alert on their own.
- The “Pizza Index” is kept as an honest placeholder: there is no free, reliable,
  machine-readable source.

## Features

| Feature | What it does |
|---|---|
| **Scale 0–4** | Calm · Watch · Elevated (alarm) · High · Critical — per domain and overall |
| **23 sources** | Authorities, network, nature, military/world, own services, lab |
| **Fusion** | Several weak signals together can raise a level (log-odds sum) |
| **Tempo** | Change over recent runs is tracked; jumps weigh more than slow creep |
| **Hysteresis** | Two matching readings to raise (level 2+ immediately), three to lower |
| **Run-down** | Once the overall level reached ≥ 2 it stays at least 1 for 12 hours |
| **Stale instead of blind** | A short outage keeps the last good value with an age note (level off); blind only after 3 hours |
| **Source scorecard** | Retrospective: for each trigger the peak level in the next 12 h |
| **Weekly review** | Minutes per level, alarms and false alarms per day |
| **Alarm dossier** | `/dossier?ts=…`: standalone page with the alert and current headlines |
| **Per weekday × hour baseline** | Median of the same hour on the same weekday (21 days) |
| **Percentile calibration** | From 120 stored values the rank in own 30-day history counts too (≥90th → 1, ≥97th → 2, ≥99.5th → 3) |
| **Local radius** | NINA/DWD warnings filtered to the warned places within ~200 km of Hamburg |
| **SSE push** | `/api/stream`: every change under 2 s, heartbeat every 15 s |
| **Alarm mail** | On level 2+, plus a notice when a source stays blind for an hour |
| **Map** | Earthquakes (USGS), GDELT conflicts, aircraft (OpenSky) on OpenStreetMap |
| **History** | 90 days stored, 30-day chart, retrospective of all alarms |
| **Offline report** | `/lagewarn/bericht`: one self-contained HTML file — printable, works without network |
| **False-alarm button** | “Happens to be nothing” is recorded and counted |
| **Android app** | Foreground service with SSE, repeating tone until acknowledged, quiet hours, widget, local log |

## How the scale works

**Levels:** `0 Calm` · `1 Watch` · `2 Elevated (alarm)` · `3 High` · `4 Critical`

**Factor → level.** Most sources are rated as a factor against their own median:

| Factor | Level |
|---|---|
| < 1.5 | 0 calm |
| ≥ 1.5 | 1 watch |
| ≥ 2.5 | 2 elevated |
| ≥ 4.0 | 3 high |

Where physics sets hard limits, an absolute scale applies: grid frequency outside
49.8–50.2 Hz → 1, below 49.5 or above 50.5 Hz → 2, below 49.0 Hz → 4. Ambient dose rate
above 0.5 µSv/h → 1, above 3 → 2. Earthquakes from M6 → 2, M7 → 3.

**Fusion (log-odds).** Each source adds weight per level (0 → 0; 1 → 0.35; 2 → 0.95;
3 → 1.70; 4 → 2.60). A group sum ≥ 1.25 raises the group to at least 2, ≥ 2.5 to 3,
≥ 4.0 to 4. This lets the scale see patterns no single source triggers.

**Hysteresis.** A jump to level 2 is confirmed immediately. Level 1 needs two matching
readings; lowering needs three.

**Baseline & percentiles.** Per source, the median of the same hour on the same weekday
over up to 21 days is used (fallback: daily median). From 120 stored values the
percentile rank in the last 30 days is added.

## Sources (23)

| # | Source | Domain | Quantity | Meaning |
|---|---|---|---|---|
| 1 | BSI CERT-Bund WID (RSS) | Cyber | new advisories/24 h, of which critical | German vulnerability picture |
| 2 | CERT-EU (RSS) | Cyber | advisories/72 h | EU picture |
| 3 | CISA KEV (JSON) | Cyber | additions/7 days | exploited vulnerabilities |
| 4 | GitHub Status | Cyber | status | outage of the attack-relevant ecosystem |
| 5 | GitHub PoC repos (`LABOR`) | Cyber | new CVE repos/24 h | exploit maturity, lead time |
| 6 | EPSS (FIRST) | Cyber | CVEs ≥ 90 % exploitation likelihood | forecast KEV confirms later |
| 7 | NINA MOWAS (BBK) | Nature | active warnings, local radius | civil protection warnings |
| 8 | NINA DWD | Nature | weather warnings, local radius | weather elsewhere causes no level |
| 9 | USGS significant | Nature | daily max magnitude | major earthquakes |
| 10 | BfS dose rate (WFS) | Nature | median/max, 1,560 stations | radiological picture |
| 11 | Wikipedia pageviews (de) | Nature | 8 crisis articles vs. prior week | population reaction |
| 12 | GDELT 15-min export | Military | material-conflict events | world events near-live |
| 13 | OpenSky (`LABOR`) | Military | aircraft over DE | airspace density |
| 14 | Pizza index (`LABOR`) | Military | – | placeholder, honestly documented |
| 15 | Markets oil/gold/VIX | Military | daily change | risk pricing, hours to days |
| 16 | Polymarket | Military | escalation markets, sum of p(yes) | aggregated forecast |
| 17 | Own services, external targets, DNS | Network | reachability | “my line” vs “the net” |
| 18 | Telegram crisis channels (`LABOR`) | Military | posts/60 min, posts with crisis keyword | social early-warning signal |
| 19 | IODA | Network | outage events/hour | global disruptions |
| 20 | Cloudflare Radar (token) | Network | verified traffic anomalies/24 h | worldwide outage patterns |
| 21 | News headlines (RSS) | Military | crisis-keyword headlines in 6 h (Tagesschau, BBC, Sky, Bild) | editorial, slower than Telegram |
| 22 | Truth Social (archive trumpstruth.org, `LABOR`) | Military | Trump posts/6 h, with crisis keyword | direct statements, noisy |
| 23 | Elbe water levels (`LABOR`) | Nature | Hamburg gauges, 7-day rank | local flood view |

## Download the app

- **Direct:** [`lagewarn-1.4.apk`](https://github.com/PawelKowalsky/lagewarn/releases/latest/download/lagewarn-1.4.apk)
- Release page: <https://github.com/PawelKowalsky/lagewarn/releases/latest>
- Repo copy: [`docs/lagewarn-1.4.apk`](docs/lagewarn-1.4.apk)
- Android 8.0+ (API 26), signed release build, no Google services.
- Permissions: Internet, notifications, foreground service, boot-completed.
- Long-press on the page shows the locally stored log — works without network.

## Run your own

Requirements: Linux, Python ≥ 3.10 (stdlib only), SQLite, systemd; HTTPS proxy optional.

```bash
sudo mkdir -p /opt/lagewarn && cd /opt/lagewarn
# copy sammler.py server.py eigene.txt web/index.html here
sudo cp systemd/*.service systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lagewarn.service lagewarn-sammler.timer
sudo systemctl start lagewarn-sammler.service
```

### Environment

| Variable | Meaning |
|---|---|
| `LAGEWARN_MAIL=1` | alarm and blind-source mail (main instance only) |
| `LAGEWARN_MAIL_AN` | recipient |
| `LAGEWARN_MAILSENDEN` | mail script (`--betreff`, text on stdin) |
| `LAGEWARN_PORT` | HTTP port (default 8777) |
| `LAGEWARN_CF_TOKEN` | file with Cloudflare API token |
| `LAGEWARN_GITHUB_CRED` | file with `https://user:token@github.com` |

### Security notes

`POST /api/feedback` and `POST /api/testalarm` are rate-limited (12/min per IP) and
reject cross-origin requests. GET endpoints are read-only. The server logs no requests.

## Privacy

No accounts, no tracking, no cookies. Only measurement values, own assessments and
your false-alarm clicks are stored. Third-party loads: OpenStreetMap tiles and Leaflet
(CDN) in the map panel only.

## Contributing

Issues and PRs welcome. New sources need a public, free endpoint, one clear metric and
a justification for the scale. Build the app with `cd android && ./gradlew assembleDebug`
(CI workflow included; release builds need `keystore.properties` — not committed).

## License

MIT — see [LICENSE](LICENSE). Source data belongs to its providers; their terms apply.
Built with [Hermes Agent](https://hermes-agent.nousresearch.com).