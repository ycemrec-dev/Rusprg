#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PROGRUZ TARAYICI — Flashscore / Soccerstand Oran Hareketi ve ROI Analizi
Streamlit Cloud ve mobil tarayıcı uyumlu tek dosyalık Türkçe sürüm (v2: 1X2 & Handikap düzeltmeli).
"""
import csv
import datetime as dt
import html
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import streamlit as st

# ========================================================== SABİTLER VE AYARLAR
DEFAULT_CFG = {
    "feed_host": "https://global.flashscore.ninja/2/x/feed",
    "lang": "en",
    "fsign": "SW9D1eZo",
    "odds_url": "https://global.ds.lsapp.eu/odds/pq_graphql",
    "project_id": "2",
    "geo_code": "UA",
    "geo_sub": "UA61",
    "bookmaker_ids": [16],
    "workers": 6,
    "timezone": 3,
    "sport_ids": {
        "football": 1,
        "basketball": 3,
        "tennis": 2,
        "hockey": 4,
        "handball": 7,
        "volleyball": 12,
    },
}

SPORTS = [
    ("football", "Futbol"),
    ("basketball", "Basketbol"),
    ("tennis", "Tenis"),
    ("hockey", "Buz Hokeyi"),
    ("handball", "Hentbol"),
    ("volleyball", "Voleybol"),
]
SPORT_TITLE = dict(SPORTS)
TITLE_TO_SPORT = {v: k for k, v in SPORTS}

MARKET_FILTERS = [
    ("Tüm Marketler", None),
    ("1X2 (Maç Sonucu)", ["1X2"]),
    ("1 veya 2 (Uzatma Dahil)", ["12"]),
    ("Alt / Üst (Toplam)", ["TOTAL"]),
    ("Handikap", ["HC", "HCS"]),
    ("KG Var / Yok", ["BTTS"]),
]
MARKET_NAME = {
    "1X2": "1X2",
    "12": "1-2",
    "TOTAL": "Alt/Üst",
    "HC": "Handikap",
    "HCS": "Set Handikap",
    "BTTS": "KG Var/Yok",
}
OUTCOME_NAME = {
    "1X2": ["1", "X", "2"],
    "12": ["1", "2"],
    "BTTS": ["KG Var", "KG Yok"],
    "TOTAL": ["Üst", "Alt"],
    "HC": ["1", "2"],
    "HCS": ["1", "2"],
}
WEEKDAYS_TR = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
OT_SPORTS = ("hockey", "basketball", "handball")

SEP_FIELD, SEP_KV = "\u00ac", "\u00f7"


# ========================================================== YARDIMCI FONKSİYONLAR
def num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    t = str(v).strip().replace("−", "-").replace(",", ".").replace(" ", "")
    if t in ("", "-", "+"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def fmt_line(v):
    f = num(v)
    if f is None:
        return str(v)
    if f == 0:
        return "0"
    return "%g" % f


def fmt_signed(v):
    f = num(v)
    if f is None:
        return str(v)
    if f == 0:
        return "0"
    return f"+{f:g}" if f > 0 else f"{f:g}"


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def fmt_time(ts, tz):
    if not ts:
        return "--:--"
    t = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc) + dt.timedelta(hours=float(tz))
    return t.strftime("%H:%M")


def today_in_tz(tz):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=float(tz))).date()


def result_text(m):
    if m["status"] == "1" or m["hs"] is None or m["as"] is None:
        return "-"
    t = f"{m['hs']}:{m['as']}"
    return f"{t} 🔴" if m["status"] == "2" else t


def default_line(lines):
    if not lines:
        return None
    return min(
        lines,
        key=lambda ln: (abs(lines[ln][0][1] - lines[ln][1][1]), abs(num(ln) or 0)),
    )


def format_outcome_label(mk, ln, idx):
    base = OUTCOME_NAME[mk][idx]
    if not ln:
        return base
    if mk in ("HC", "HCS"):
        L = num(ln)
        if L is not None:
            side_l = fmt_signed(L if idx == 0 else -L)
            return f"{base} ({side_l})"
    return f"{base} ({ln})"


# ========================================================== FLASHSCORE PARSER
def parse_fields(section):
    out = {}
    for part in section.split(SEP_FIELD):
        if SEP_KV in part:
            k, _, v = part.partition(SEP_KV)
            out[k] = v
    return out


def parse_list_feed(raw):
    leagues, cur = [], None
    for sec in raw.split("~"):
        f = parse_fields(sec)
        if "ZA" in f:
            cur = {"name": f["ZA"], "matches": []}
            leagues.append(cur)
            continue
        if "AA" in f and cur is not None and f.get("AE"):
            home_ids = [f[k] for k in ("PX", "JA", "FH") if f.get(k)]
            away_ids = [f[k] for k in ("PY", "JB", "FK") if f.get(k)]
            cur["matches"].append(
                {
                    "id": f["AA"],
                    "ts": _int(f.get("AD")) or 0,
                    "status": f.get("AB", "1"),
                    "home": f.get("AE", ""),
                    "away": f.get("AF", ""),
                    "hs": _int(f.get("AG")),
                    "as": _int(f.get("AH")),
                    "home_ids": home_ids,
                    "away_ids": away_ids,
                    "odds": {},
                }
            )
    return [lg for lg in leagues if lg["matches"]]


def scope_rank(scope, sport, market):
    sc = (scope or "").upper()
    if any(w in sc for w in ("HALF", "QUARTER", "PERIOD", "INNING")):
        return 99
    order = ["FULL_TIME", "FULL_TIME_INCLUDING_OVERTIME", "FULL_TIME_INCLUDING_OT", "REGULAR_TIME"]
    if sport in OT_SPORTS and market in ("12", "TOTAL", "HC"):
        order = ["FULL_TIME_INCLUDING_OVERTIME", "FULL_TIME_INCLUDING_OT", "FULL_TIME", "REGULAR_TIME"]
    return order.index(sc) if sc in order else 50


def _pair(e):
    v = num(e.get("value"))
    if v is None:
        return None
    o = num(e.get("opening"))
    return [o if o is not None else v, v]


def _line_val(e):
    h = e.get("handicap")
    if isinstance(h, dict):
        h = h.get("value")
    return num(h) if h not in (None, "") else None


def _side_of(e, home_ids, away_ids):
    sel = (e.get("selection") or e.get("winner") or "").upper()
    if sel in ("HOME", "1"):
        return "HOME"
    if sel in ("AWAY", "2"):
        return "AWAY"
    if sel in ("DRAW", "X"):
        return "DRAW"
    if "eventParticipantId" in e:
        epid = e.get("eventParticipantId")
        if epid is None or str(epid).strip() == "":
            return "DRAW"
        s_epid = str(epid)
        if s_epid in home_ids:
            return "HOME"
        if s_epid in away_ids:
            return "AWAY"
    return None


def _parse_1x2(ents, home_ids, away_ids):
    home = draw = away = None
    unmatched = []
    for e in ents:
        p = _pair(e)
        if p is None:
            continue
        side = _side_of(e, home_ids, away_ids)
        if side == "HOME" and home is None:
            home = p
        elif side == "DRAW" and draw is None:
            draw = p
        elif side == "AWAY" and away is None:
            away = p
        else:
            unmatched.append(p)
    for p in unmatched:
        if home is None:
            home = p
        elif away is None:
            away = p
        elif draw is None:
            draw = p
    if home and draw and away:
        return [home, draw, away]
    return None


def _parse_12(ents, home_ids, away_ids):
    home = away = None
    unmatched = []
    for e in ents:
        p = _pair(e)
        if p is None:
            continue
        side = _side_of(e, home_ids, away_ids)
        if side == "HOME" and home is None:
            home = p
        elif side == "AWAY" and away is None:
            away = p
        else:
            unmatched.append(p)
    for p in unmatched:
        if home is None:
            home = p
        elif away is None:
            away = p
    if home and away:
        return [home, away]
    return None


def _group_totals(entries):
    groups = {}
    for e in entries:
        hv, p = _line_val(e), _pair(e)
        if hv is None or p is None:
            continue
        ln = fmt_line(hv)
        sel = (e.get("selection") or "").upper()
        g = groups.setdefault(ln, [None, None, []])
        if sel == "OVER":
            g[0] = p
        elif sel == "UNDER":
            g[1] = p
        else:
            g[2].append(p)
    out = {}
    for ln, (a, b, fb) in groups.items():
        for p in fb:
            if a is None:
                a = p
            elif b is None:
                b = p
        if a and b:
            out[ln] = [a, b]
    return out


def _group_handicap(entries, home_ids, away_ids):
    """Ev sahibi baremine göre karşıt işaretli (Ev -1.5 / Dep +1.5) eşleştirme yapar."""
    groups_opp = {}
    groups_same = {}
    identified_any = False

    for e in entries:
        hv, p = _line_val(e), _pair(e)
        if hv is None or p is None:
            continue
        side = _side_of(e, home_ids, away_ids)
        if side == "HOME":
            identified_any = True
            ln = fmt_line(hv)
            groups_opp.setdefault(ln, [None, None])[0] = p
            groups_same.setdefault(ln, [None, None])[0] = p
        elif side == "AWAY":
            identified_any = True
            ln_opp = fmt_line(-hv)
            ln_same = fmt_line(hv)
            groups_opp.setdefault(ln_opp, [None, None])[1] = p
            groups_same.setdefault(ln_same, [None, None])[1] = p

    out = {ln: pair for ln, pair in groups_opp.items() if pair[0] and pair[1]}
    if out:
        return out

    # Eğer büro iki tarafı da aynı işaretle gönderiyorsa yedek olarak kabul et
    if identified_any:
        out_same = {ln: pair for ln, pair in groups_same.items() if pair[0] and pair[1]}
        if out_same:
            return out_same

    # Kimlik eşleşmesi hiç yoksa ham barem çiftine düş
    raw_g = {}
    for e in entries:
        hv, p = _line_val(e), _pair(e)
        if hv is None or p is None:
            continue
        ln = fmt_line(hv)
        raw_g.setdefault(ln, []).append(p)
    return {ln: ps[:2] for ln, ps in raw_g.items() if len(ps) >= 2}


def parse_odds(js, sport, pref_ids=(), home_ids=(), away_ids=()):
    ev = ((js or {}).get("data") or {}).get("findOddsByEventId") or {}
    items = ev.get("odds") or []
    if not items:
        return {}, {}
    by_bk = {}
    for it in items:
        by_bk.setdefault(str(it.get("bookmakerId")), []).append(it)
    bk = next((str(p) for p in pref_ids if str(p) in by_bk), None) or max(
        by_bk, key=lambda k: len(by_bk[k])
    )
    names = {}
    for b in ((ev.get("settings") or {}).get("bookmakers") or []):
        inner = b.get("bookmaker") or {}
        if inner.get("id") is not None:
            names[str(inner["id"])] = inner.get("name")

    h_set = {str(x) for x in home_ids if x}
    a_set = {str(x) for x in away_ids if x}
    best = {}

    def put(key, rank, data):
        if data and (key not in best or rank < best[key][0]):
            best[key] = (rank, data)

    combos = set()
    raw_samples = {}
    for it in by_bk[bk]:
        bt = (it.get("bettingType") or "").upper()
        sc = it.get("bettingScope") or ""
        ents = it.get("odds") or []
        combos.add((bt, sc))
        if bt in ("HOME_DRAW_AWAY", "ASIAN_HANDICAP", "HANDICAP") and bt not in raw_samples:
            raw_samples[bt] = ents[:4]

        if bt == "HOME_DRAW_AWAY" and len(ents) >= 3:
            put("1X2", scope_rank(sc, sport, "1X2"), _parse_1x2(ents, h_set, a_set))
        elif bt == "HOME_AWAY" and len(ents) >= 2:
            put("12", scope_rank(sc, sport, "12"), _parse_12(ents, h_set, a_set))
        elif bt == "BOTH_TEAMS_TO_SCORE":
            yes = no = None
            for e in ents:
                flag, sel = e.get("bothTeamsToScore"), (e.get("selection") or "").upper()
                if flag is True or sel == "YES":
                    yes = _pair(e)
                elif flag is False or sel == "NO":
                    no = _pair(e)
            if not (yes and no) and len(ents) >= 2:
                yes, no = _pair(ents[0]), _pair(ents[1])
            if yes and no:
                put("BTTS", scope_rank(sc, sport, "BTTS"), [yes, no])
        elif bt == "OVER_UNDER":
            put("TOTAL", scope_rank(sc, sport, "TOTAL"), _group_totals(ents))
        elif bt in ("ASIAN_HANDICAP", "HANDICAP"):
            is_sets = "SET" in sc.upper() and sport in ("tennis", "volleyball")
            key = "HCS" if is_sets else "HC"
            put(key, scope_rank(sc, sport, key), _group_handicap(ents, h_set, a_set))

    odds = {k: v[1] for k, v in best.items()}
    return odds, {
        "bookmaker": names.get(bk, bk),
        "combos": sorted(combos),
        "raw_samples": raw_samples,
    }


# ========================================================== AĞ İSTEKLERİ
def http_get(url, headers=None, timeout=20):
    h = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://www.flashscore.com/",
        "Origin": "https://www.flashscore.com",
    }
    h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def feed_url(cfg, sport_key, day, tz):
    tzp = int(tz) if float(tz) == int(tz) else tz
    return f"{cfg['feed_host']}/f_{cfg['sport_ids'][sport_key]}_{day}_{tzp}_{cfg['lang']}_1"


def fetch_feed(cfg, sport_key, day, tz):
    return http_get(feed_url(cfg, sport_key, day, tz), {"x-fsign": cfg["fsign"]})


def fetch_odds_raw(cfg, event_id):
    q = {
        "_hash": "oce",
        "eventId": event_id,
        "projectId": cfg["project_id"],
        "geoIpCode": cfg["geo_code"],
    }
    if cfg.get("geo_sub"):
        q["geoIpSubdivisionCode"] = cfg["geo_sub"]
    url = cfg["odds_url"] + "?" + urllib.parse.urlencode(q)
    last = None
    for _ in range(2):
        try:
            return json.loads(http_get(url, {"x-fsign": cfg["fsign"]}, timeout=15))
        except Exception as e:
            last = e
    raise RuntimeError(str(last))


def fetch_single_sport(cfg, sport_key, day, tz, max_matches=0, progress_bar=None):
    if progress_bar:
        progress_bar.progress(0.05, text=f"{SPORT_TITLE[sport_key]}: Maç listesi çekiliyor...")
    raw = fetch_feed(cfg, sport_key, day, tz)
    leagues = parse_list_feed(raw)
    all_matches = [m for lg in leagues for m in lg["matches"]]

    if max_matches and max_matches > 0 and len(all_matches) > max_matches:
        allowed_ids = {m["id"] for m in all_matches[:max_matches]}
        trimmed = []
        for lg in leagues:
            ms = [m for m in lg["matches"] if m["id"] in allowed_ids]
            if ms:
                trimmed.append({"name": lg["name"], "matches": ms})
        leagues = trimmed
        all_matches = [m for lg in leagues for m in lg["matches"]]

    total = len(all_matches)
    if total == 0:
        if progress_bar:
            progress_bar.progress(1.0, text="Maç bulunamadı.")
        return leagues, 0

    def _work(m):
        try:
            odds, _ = parse_odds(
                fetch_odds_raw(cfg, m["id"]),
                sport_key,
                cfg["bookmaker_ids"],
                m.get("home_ids", ()),
                m.get("away_ids", ()),
            )
            return m, odds, False
        except Exception:
            return m, {}, True

    errors = 0
    done = 0
    with ThreadPoolExecutor(max_workers=int(cfg["workers"])) as ex:
        futures = [ex.submit(_work, m) for m in all_matches]
        for fut in as_completed(futures):
            m, odds, is_err = fut.result()
            done += 1
            if is_err:
                errors += 1
            else:
                m["odds"] = odds
            if progress_bar and (done % 3 == 0 or done == total):
                progress_bar.progress(
                    min(1.0, done / total),
                    text=f"{SPORT_TITLE[sport_key]}: Oranlar çekiliyor ({done}/{total})",
                )
    return leagues, errors


def run_diagnostics(cfg, sport_key, day=0, tz=3):
    lines = []
    url = feed_url(cfg, sport_key, day, tz)
    lines.append(f"Maç Akış URL: {url}")
    raw = fetch_feed(cfg, sport_key, day, tz)
    leagues = parse_list_feed(raw)
    n = sum(len(lg["matches"]) for lg in leagues)
    lines.append(f"Alınan boyut: {len(raw)} karakter | Lig: {len(leagues)} | Maç: {n}")
    if not n:
        lines.append("Uyarı: Liste boş döndü. Bölge, x-fsign veya ağ bağlantısını kontrol edin.")
        return "\n".join(lines)

    m = next((x for lg in leagues for x in lg["matches"] if x["status"] != "3"), leagues[0]["matches"][0])
    lines.append(f"Örnek maç: {m['home']} - {m['away']} (ID: {m['id']})")
    lines.append(f"Feed Kimlikleri -> Ev: {m.get('home_ids')} | Dep: {m.get('away_ids')}")

    js = fetch_odds_raw(cfg, m["id"])
    odds, info = parse_odds(js, sport_key, cfg["bookmaker_ids"], m.get("home_ids", ()), m.get("away_ids", ()))
    lines.append(f"Seçilen büro: {info.get('bookmaker', 'Yok')}")
    lines.append("Bulunan marketler: " + (", ".join(odds.keys()) or "YOK"))
    if "1X2" in odds:
        lines.append(f"Ayrıştırılan 1X2 [1, X, 2]: {odds['1X2']}")
    if "HC" in odds:
        dl = default_line(odds["HC"])
        lines.append(f"Ayrıştırılan Ana Handikap ({dl}): {odds['HC'].get(dl)}")

    samples = info.get("raw_samples") or {}
    if samples:
        lines.append("\n--- HAM ORAN ALANLARI (KONTROL) ---")
        for bt, ents in samples.items():
            lines.append(f"[{bt}]: {json.dumps(ents, ensure_ascii=False)}")
    return "\n".join(lines)


# ========================================================== FİLTRE VE ROI MOTORU
def qualifies(o, c, rise, fall):
    if rise and (rise[0] is not None or rise[1] is not None) and c > o:
        if (rise[0] is None or o <= rise[0] + 1e-9) and (rise[1] is None or c >= rise[1] - 1e-9):
            return "rise"
    if fall and (fall[0] is not None or fall[1] is not None) and c < o:
        if (fall[0] is None or o >= fall[0] - 1e-9) and (fall[1] is None or c <= fall[1] + 1e-9):
            return "fall"
    return None


def iter_cells(odds, markets=None):
    for mk, val in odds.items():
        if markets is not None and mk not in markets:
            continue
        if isinstance(val, dict):
            for ln in sorted(val, key=lambda s: num(s) if num(s) is not None else 0):
                for i, p in enumerate(val[ln]):
                    yield mk, ln, i, p
        else:
            for i, p in enumerate(val):
                yield mk, None, i, p


def evaluate_cell(sport, market, line, idx, hs, as_):
    if hs is None or as_ is None:
        return None
    if market == "1X2":
        return [hs > as_, hs == as_, hs < as_][idx] if sport == "football" else None
    if market == "12":
        return None if hs == as_ else ((hs > as_) if idx == 0 else (as_ > hs))
    if market == "BTTS":
        both = hs > 0 and as_ > 0
        return both if idx == 0 else (not both)
    if market in ("TOTAL", "HC", "HCS"):
        L = num(line)
        if L is None:
            return None
        if market == "TOTAL":
            if sport in ("tennis", "volleyball"):
                return None
            t = hs + as_
            return None if t == L else ((t > L) if idx == 0 else (t < L))
        if market == "HC" and sport in ("tennis", "volleyball"):
            return None
        if abs(L * 2 - round(L * 2)) > 1e-9:
            return None
        d = hs + L - as_
        return None if d == 0 else ((d > 0) if idx == 0 else (d < 0))
    return None


def filter_matches(sport_key, leagues, rise=None, fall=None, markets=None, tz=3):
    rows = []
    matched_ids = set()
    for lg in leagues:
        for m in lg["matches"]:
            for mk, ln, i, (o, c) in iter_cells(m["odds"], markets):
                direction = qualifies(o, c, rise, fall)
                if not direction:
                    continue
                matched_ids.add(m["id"])
                fin = m["status"] == "3"
                won = evaluate_cell(sport_key, mk, ln, i, m["hs"], m["as"]) if fin else None
                diff = c - o
                pct = ((c - o) / o * 100.0) if o else 0.0
                rows.append(
                    {
                        "sport": SPORT_TITLE[sport_key],
                        "league": lg["name"],
                        "time": fmt_time(m["ts"], tz),
                        "home": m["home"],
                        "away": m["away"],
                        "match": f"{m['home']} - {m['away']}",
                        "market": MARKET_NAME[mk],
                        "line": ln or "",
                        "outcome": format_outcome_label(mk, ln, i),
                        "open": o,
                        "cur": c,
                        "diff": diff,
                        "pct": pct,
                        "dir": "Yükseliş" if direction == "rise" else "Düşüş",
                        "score": result_text(m),
                        "won": won,
                    }
                )
    return rows, matched_ids


def build_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(
        [
            "Spor",
            "Lig",
            "Saat",
            "Ev Sahibi",
            "Deplasman",
            "Market",
            "Barem",
            "Tercih",
            "Yön",
            "Açılış Oran",
            "Güncel Oran",
            "Fark",
            "Skor",
            "Sonuç",
        ]
    )
    for r in rows:
        w.writerow(
            [
                r["sport"],
                r["league"],
                r["time"],
                r["home"],
                r["away"],
                r["market"],
                r["line"],
                r["outcome"],
                r["dir"],
                f"{r['open']:.2f}".replace(".", ","),
                f"{r['cur']:.2f}".replace(".", ","),
                f"{r['diff']:+.2f}".replace(".", ","),
                r["score"],
                {True: "Kazandı", False: "Kaybetti", None: ""}[r["won"]],
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


# ========================================================== DEMO VERİLERİ
def make_demo(sport_key):
    base = int(dt.datetime.now(dt.timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0).timestamp())

    def m(i, mins, home, away, odds, status="1", hs=None, as_=None):
        return {
            "id": f"D{i:03d}",
            "ts": base + mins * 60,
            "status": status,
            "home": home,
            "away": away,
            "hs": hs,
            "as": as_,
            "home_ids": [],
            "away_ids": [],
            "odds": odds,
        }

    def o(x, y):
        return [x, y]

    demo_map = {
        "football": [
            {
                "name": "ENGLAND: Premier League",
                "matches": [
                    m(
                        1,
                        0,
                        "Aston Villa",
                        "Chelsea",
                        {
                            "1X2": [o(4.20, 4.46), o(3.60, 3.70), o(1.70, 1.88)],
                            "TOTAL": {
                                "1.5": [o(1.30, 1.25), o(3.60, 3.80)],
                                "2.5": [o(2.05, 2.10), o(1.85, 1.82)],
                                "3.5": [o(3.50, 3.60), o(1.30, 1.30)],
                            },
                            "HC": {"-0.5": [o(1.80, 1.74), o(2.00, 2.04)]},
                            "BTTS": [o(1.80, 1.91), o(1.90, 1.85)],
                        },
                        "3",
                        2,
                        1,
                    ),
                    m(
                        2,
                        150,
                        "Liverpool",
                        "Manchester City",
                        {
                            "1X2": [o(3.90, 3.90), o(4.06, 4.06), o(2.53, 1.91)],
                            "TOTAL": {"2.5": [o(1.95, 2.10), o(1.90, 1.82)]},
                            "HC": {"0": [o(2.30, 2.50), o(1.60, 1.55)]},
                            "BTTS": [o(1.70, 1.75), o(2.00, 1.97)],
                        },
                        "3",
                        1,
                        2,
                    ),
                ],
            },
            {
                "name": "SPAIN: LaLiga",
                "matches": [
                    m(
                        3,
                        180,
                        "Celta Vigo",
                        "Real Sociedad",
                        {
                            "1X2": [o(2.61, 2.61), o(3.34, 3.34), o(2.91, 2.91)],
                            "TOTAL": {
                                "2.5": [o(2.68, 1.63), o(1.45, 2.43)],
                                "3.5": [o(4.50, 3.00), o(1.20, 1.40)],
                            },
                            "HC": {"-1": [o(2.15, 2.15), o(1.77, 1.77)]},
                            "BTTS": [o(1.61, 1.61), o(2.25, 2.25)],
                        },
                        "3",
                        3,
                        0,
                    )
                ],
            },
        ],
        "basketball": [
            {
                "name": "EUROPE: Euroleague",
                "matches": [
                    m(
                        10,
                        90,
                        "Fenerbahce",
                        "Olympiacos",
                        {
                            "12": [o(2.45, 1.62), o(1.55, 2.30)],
                            "TOTAL": {"162.5": [o(1.90, 1.85), o(1.90, 1.95)]},
                            "HC": {"-2.5": [o(2.20, 1.72), o(1.68, 2.10)]},
                        },
                        "3",
                        86,
                        78,
                    )
                ],
            }
        ],
        "hockey": [
            {
                "name": "RUSSIA: KHL",
                "matches": [
                    m(
                        4,
                        0,
                        "Ak Bars",
                        "CSKA Moscow",
                        {
                            "1X2": [o(2.80, 2.30), o(4.10, 3.90), o(1.22, 1.88)],
                            "12": [o(2.34, 2.10), o(1.60, 1.80)],
                            "TOTAL": {
                                "4.5": [o(3.34, 1.55), o(1.30, 2.40)],
                                "5.5": [o(2.40, 2.20), o(1.50, 1.60)],
                            },
                            "HC": {"1.5": [o(1.40, 1.45), o(2.77, 2.70)]},
                        },
                        "3",
                        3,
                        4,
                    )
                ],
            }
        ],
        "tennis": [
            {
                "name": "ATP - SINGLES: Stockholm",
                "matches": [
                    m(
                        6,
                        0,
                        "Kubler J.",
                        "Djumhur D.",
                        {
                            "12": [o(1.20, 1.85), o(4.40, 1.95)],
                            "TOTAL": {"19.5": [o(1.90, 1.90), o(1.86, 1.86)]},
                            "HC": {"-4.5": [o(1.86, 1.86), o(1.80, 1.80)]},
                            "HCS": {"1.5": [o(1.04, 1.04), o(8.10, 8.10)]},
                        },
                        "3",
                        2,
                        0,
                    )
                ],
            }
        ],
        "handball": [
            {
                "name": "GERMANY: Bundesliga",
                "matches": [
                    m(
                        11,
                        120,
                        "THW Kiel",
                        "Flensburg-H.",
                        {
                            "12": [o(2.35, 1.65), o(1.60, 2.25)],
                            "TOTAL": {"58.5": [o(2.10, 1.75), o(1.72, 2.05)]},
                        },
                        "3",
                        32,
                        28,
                    )
                ],
            }
        ],
        "volleyball": [
            {
                "name": "TURKEY: Efeler Ligi",
                "matches": [
                    m(
                        7,
                        60,
                        "Gaziantep Genclik",
                        "Yesilkent Spor",
                        {
                            "12": [o(1.91, 1.91), o(1.22, 1.75)],
                            "TOTAL": {"160.5": [o(1.90, 1.90), o(1.80, 1.80)]},
                            "HCS": {"-1.5": [o(2.10, 2.10), o(1.70, 1.70)]},
                        },
                        "3",
                        0,
                        3,
                    )
                ],
            }
        ],
    }
    return demo_map.get(sport_key, [])


# ========================================================== MOBİL KART GÖRÜNÜMÜ
def badge_html(label, pair, highlight=False):
    if not pair:
        return ""
    o, c = pair
    if c > o:
        arrow, cls = "↑", "up"
    elif c < o:
        arrow, cls = "↓", "down"
    else:
        arrow, cls = "•", "eq"
    hl_cls = " hl" if highlight else ""
    diff_txt = f"{o:.2f}→{c:.2f}" if abs(c - o) >= 0.005 else f"{c:.2f}"
    return (
        f'<span class="odd-pill {cls}{hl_cls}">'
        f'<span class="pill-lbl">{html.escape(label)}</span> '
        f'<span class="pill-val">{arrow} {diff_txt}</span>'
        f"</span>"
    )


def render_match_card(m, tz, hl_set=None):
    hl_set = hl_set or set()
    time_s = fmt_time(m["ts"], tz)
    home = html.escape(m["home"])
    away = html.escape(m["away"])
    score = html.escape(result_text(m))

    pills = []
    odds = m.get("odds") or {}

    for mk in ("1X2", "12", "BTTS"):
        if mk in odds:
            for idx, pair in enumerate(odds[mk]):
                lbl = OUTCOME_NAME[mk][idx]
                pills.append(badge_html(lbl, pair, (mk, None, idx) in hl_set))

    for mk, prefix in (("TOTAL", "T"), ("HC", "H"), ("HCS", "Set")):
        if mk in odds and odds[mk]:
            lines = odds[mk]
            chosen = next((ln for (h_mk, ln, _) in hl_set if h_mk == mk and ln in lines), None)
            ln = chosen or default_line(lines)
            if ln in lines:
                names = OUTCOME_NAME[mk]
                L = num(ln)
                for idx, pair in enumerate(lines[ln]):
                    if mk == "TOTAL":
                        lbl = f"{names[idx]} {ln}"
                    else:
                        side_l = fmt_signed(L if idx == 0 else -L) if L is not None else ln
                        lbl = f"{prefix}{names[idx]} ({side_l})"
                    pills.append(badge_html(lbl, pair, (mk, ln, idx) in hl_set))

    pills_html = "".join(pills) if pills else '<span class="muted">Oran verisi yok</span>'
    st.markdown(
        f"""
        <div class="m-card">
          <div class="m-top">
            <span class="m-time">{time_s}</span>
            <span class="m-teams">{home} — {away}</span>
            <span class="m-score">{score}</span>
          </div>
          <div class="m-odds">{pills_html}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ========================================================== STREAMLIT ARAYÜZÜ
def main():
    st.set_page_config(
        page_title="Progruz Oran Tarayıcı",
        page_icon="📉",
        layout="wide",
        initial_sidebar_state="collapsed",
    )

    st.markdown(
        """
        <style>
        .block-container { padding-top: 1rem; padding-bottom: 2rem; max-width: 1100px; }
        .m-card {
            background: #152033;
            border: 1px solid #26385a;
            border-radius: 10px;
            padding: 10px 12px;
            margin-bottom: 8px;
        }
        .m-top {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 8px;
            margin-bottom: 8px;
            font-size: 0.92rem;
        }
        .m-time { color: #9ab0cc; font-weight: 600; white-space: nowrap; }
        .m-teams { color: #eef4fc; font-weight: 700; flex: 1; }
        .m-score {
            background: #0a1119;
            color: #f5c542;
            padding: 2px 8px;
            border-radius: 6px;
            font-weight: 700;
            white-space: nowrap;
        }
        .m-odds { display: flex; flex-wrap: wrap; gap: 6px; }
        .odd-pill {
            display: inline-flex;
            align-items: center;
            gap: 4px;
            background: #1c2b45;
            border: 1px solid #2d4268;
            border-radius: 6px;
            padding: 3px 7px;
            font-size: 0.78rem;
            color: #e8eef7;
        }
        .odd-pill.up .pill-val { color: #2ecc71; font-weight: 700; }
        .odd-pill.down .pill-val { color: #ff5c5c; font-weight: 700; }
        .odd-pill.eq .pill-val { color: #cbd6e6; font-weight: 600; }
        .odd-pill.hl { border: 2px solid #f5c542; background: #2b3547; }
        .pill-lbl { color: #9ab0cc; }
        .muted { color: #7f8da3; font-size: 0.82rem; }
        .lg-hdr {
            background: #0a1119;
            color: #f5c542;
            padding: 6px 10px;
            border-radius: 6px;
            font-weight: 700;
            font-size: 0.86rem;
            margin: 12px 0 6px 0;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.title("📉 Progruz — Oran Hareketi ve ROI Tarayıcı")
    st.caption("Flashscore / Soccerstand açılış–güncel oran değişimlerini tarar ve geçmiş maçlarda ROI hesaplar.")

    if "cache" not in st.session_state:
        st.session_state["cache"] = {}
    if "active_key" not in st.session_state:
        st.session_state["active_key"] = None
    if "is_demo" not in st.session_state:
        st.session_state["is_demo"] = False
    if "filter_cfg" not in st.session_state:
        st.session_state["filter_cfg"] = None

    # ---------- 1. VERİ SEÇİM PANELİ
    c1, c2, c3 = st.columns([2, 2, 1])
    with c1:
        sport_label = st.selectbox("Spor Dalı (Sadece seçili branş yüklenir)", [t for _, t in SPORTS], index=0)
        sport_key = TITLE_TO_SPORT[sport_label]
    with c3:
        tz = st.selectbox("Saat Dilimi", list(range(-12, 15)), index=15, format_func=lambda h: f"GMT{h:+d}")
    with c2:
        today = today_in_tz(tz)
        day_offsets = list(range(-7, 8))
        day_labels = {}
        for off in day_offsets:
            d = today + dt.timedelta(days=off)
            prefix = "Bugün" if off == 0 else WEEKDAYS_TR[d.weekday()]
            day_labels[off] = f"{prefix} · {d.strftime('%d.%m.%Y')}"
        day_off = st.selectbox("Tarih", day_offsets, index=7, format_func=lambda o: day_labels[o])

    with st.expander("⚙️ Gelişmiş Ayarlar (Büro ID, Hız Limiti, Bağlantı)", expanded=False):
        ac1, ac2, ac3 = st.columns(3)
        with ac1:
            bk_raw = st.text_input(
                "Tercih Edilen Büro ID'leri",
                value="16",
                help="Virgülle ayırın. Bulunamazsa en çok market sunan büro seçilir.",
            )
            workers = st.slider("Paralel İstek Sayısı", 2, 12, 6)
        with ac2:
            geo_code = st.text_input("Geo Kodu", value=DEFAULT_CFG["geo_code"])
            geo_sub = st.text_input("Alt Bölge Kodu", value=DEFAULT_CFG["geo_sub"])
        with ac3:
            fsign = st.text_input("Flashscore x-fsign", value=DEFAULT_CFG["fsign"])
            max_matches = st.number_input("Maks. Maç Limiti (0 = Tümü)", min_value=0, max_value=2000, value=0, step=25)

    cfg = dict(DEFAULT_CFG)
    cfg["timezone"] = tz
    cfg["workers"] = workers
    cfg["geo_code"] = geo_code.strip() or "UA"
    cfg["geo_sub"] = geo_sub.strip()
    cfg["fsign"] = fsign.strip() or DEFAULT_CFG["fsign"]
    cfg["bookmaker_ids"] = [int(x.strip()) for x in bk_raw.split(",") if x.strip().isdigit()] or [16]

    b1, b2, b3 = st.columns(3)
    with b1:
        btn_load = st.button("🔄 Verileri Çek", type="primary", use_container_width=True)
    with b2:
        btn_demo = st.button("🧪 Demo Verisi Yükle", use_container_width=True)
    with b3:
        btn_diag = st.button("🩺 Bağlantı Testi", use_container_width=True)

    cache_key = (sport_key, day_off, tz)

    if btn_diag:
        with st.spinner("Flashscore bağlantısı ve ham alanlar kontrol ediliyor..."):
            try:
                report = run_diagnostics(cfg, sport_key, day_off, tz)
                st.code(report, language="text")
            except Exception as e:
                st.error(f"Bağlantı testi başarısız: {e}")

    if btn_demo:
        st.session_state["cache"][cache_key] = make_demo(sport_key)
        st.session_state["active_key"] = cache_key
        st.session_state["is_demo"] = True
        st.success(f"{sport_label} için demo verisi yüklendi.")

    if btn_load:
        pbar = st.progress(0.0, text="Başlatılıyor...")
        try:
            leagues, errs = fetch_single_sport(
                cfg, sport_key, day_off, tz, max_matches=int(max_matches), progress_bar=pbar
            )
            st.session_state["cache"][cache_key] = leagues
            st.session_state["active_key"] = cache_key
            st.session_state["is_demo"] = False
            pbar.empty()
            total_m = sum(len(lg["matches"]) for lg in leagues)
            msg = f"{sport_label} ({day_labels[day_off]}): {total_m} maç yüklendi."
            if errs:
                msg += f" ({errs} maçta oran alınamadı)"
            st.success(msg)
        except Exception as e:
            pbar.empty()
            st.error(f"Veri çekilirken hata oluştu: {e}\n\nBağlantı Testi butonunu kullanarak detayları görebilirsiniz.")

    # ---------- 2. FİLTRE PANELİ
    st.divider()
    with st.expander("🎯 Oran Hareketi Filtreleri (Yükseliş / Düşüş)", expanded=True):
        fc1, fc2 = st.columns(2)
        with fc1:
            st.markdown("**🟢 Yükseliş (Tuzak / Oran Artışı)**")
            r_col1, r_col2 = st.columns(2)
            rA_txt = r_col1.text_input("Açılış en fazla (≤)", key="rA", placeholder="örn. 1.30")
            rB_txt = r_col2.text_input("Güncel en az (≥)", key="rB", placeholder="örn. 1.80")
        with fc2:
            st.markdown("**🔴 Düşüş (Yüklenme / Progruz)**")
            f_col1, f_col2 = st.columns(2)
            fC_txt = f_col1.text_input("Açılış en az (≥)", key="fC", placeholder="örn. 2.20")
            fD_txt = f_col2.text_input("Güncel en fazla (≤)", key="fD", placeholder="örn. 1.70")

        m_col1, m_col2, m_col3 = st.columns([2, 1, 1])
        with m_col1:
            mk_label = st.selectbox("Market Filtresi", [n for n, _ in MARKET_FILTERS])
        with m_col2:
            st.write("")
            btn_apply = st.button("Filtreyi Uygula", type="primary", use_container_width=True)
        with m_col3:
            st.write("")
            btn_reset = st.button("Sıfırla", use_container_width=True)

    if btn_apply:
        rA, rB, fC, fD = num(rA_txt), num(rB_txt), num(fC_txt), num(fD_txt)
        rise = (rA, rB) if (rA is not None or rB is not None) else None
        fall = (fC, fD) if (fC is not None or fD is not None) else None
        if not rise and not fall:
            st.warning("En az bir yükseliş veya düşüş kriteri girin.")
        else:
            st.session_state["filter_cfg"] = {
                "rise": rise,
                "fall": fall,
                "markets": dict(MARKET_FILTERS)[mk_label],
                "mk_label": mk_label,
            }

    if btn_reset:
        st.session_state["filter_cfg"] = None

    # ---------- 3. SONUÇLAR VE LİSTELER
    leagues = st.session_state["cache"].get(cache_key)
    if leagues is None:
        st.info(
            f"**{sport_label}** ({day_labels[day_off]}) için henüz veri yüklenmedi. "
            "Yukarıdan **Verileri Çek** veya **Demo Verisi Yükle** butonuna basın."
        )
        return

    total_loaded = sum(len(lg["matches"]) for lg in leagues)
    mode_tag = " · 🧪 DEMO" if st.session_state["is_demo"] else ""
    st.caption(f"Aktif veri: **{sport_label}** | {day_labels[day_off]} | Toplam **{total_loaded}** maç{mode_tag}")

    fcfg = st.session_state["filter_cfg"]
    rows, matched_ids = ([], set())
    hl_map = {}

    if fcfg:
        rows, matched_ids = filter_matches(
            sport_key,
            leagues,
            rise=fcfg["rise"],
            fall=fcfg["fall"],
            markets=fcfg["markets"],
            tz=tz,
        )
        for lg in leagues:
            for m in lg["matches"]:
                hits = set()
                for mk, ln, i, (o, c) in iter_cells(m["odds"], fcfg["markets"]):
                    if qualifies(o, c, fcfg["rise"], fcfg["fall"]):
                        hits.add((mk, ln, i))
                if hits:
                    hl_map[m["id"]] = hits

    tab_filter, tab_all = st.tabs(["🎯 Filtre Sonuçları & ROI", "📋 Tüm Maçlar (Lig Görünümü)"])

    with tab_filter:
        if not fcfg:
            st.info("Filtre uygulandığında eşleşen oran hareketleri, başarı yüzdesi ve ROI istatistikleri burada görünür.")
        elif not rows:
            st.warning("Girdiğiniz kriterlere uyan oran hareketi bulunamadı.")
        else:
            ev = [r for r in rows if r["won"] is not None]
            wins = sum(1 for r in ev if r["won"])
            win_pct = (100.0 * wins / len(ev)) if ev else None
            roi = (sum((r["cur"] - 1.0) if r["won"] else -1.0 for r in ev) / len(ev) * 100.0) if ev else None

            mc1, mc2, mc3, mc4 = st.columns(4)
            mc1.metric("Eşleşen Maç", len(matched_ids))
            mc2.metric("Eşleşen Oran", len(rows))
            mc3.metric("İsabet", f"{wins}/{len(ev)} (%{win_pct:.0f})" if ev else "Bekliyor")
            mc4.metric("ROI (Güncel)", f"{roi:+.1f}%" if roi is not None else "-")

            st.download_button(
                "📥 Filtrelenenleri CSV (Excel) Olarak İndir",
                data=build_csv(rows),
                file_name=f"progruz_{sport_key}_{day_off:+d}.csv",
                mime="text/csv",
                use_container_width=True,
            )

            table_data = []
            for r in rows:
                dir_icon = "🟢 ↑" if r["dir"] == "Yükseliş" else "🔴 ↓"
                res_icon = {True: "✅", False: "❌", None: "⏳"}[r["won"]]
                table_data.append(
                    {
                        "Saat": r["time"],
                        "Lig": r["league"],
                        "Maç": r["match"],
                        "Market": r["market"],
                        "Tercih": r["outcome"],
                        "Hareket": f"{dir_icon} {r['open']:.2f} → {r['cur']:.2f}",
                        "Fark": f"{r['diff']:+.2f} (%{r['pct']:+.0f})",
                        "Skor": r["score"],
                        "Sonuç": res_icon,
                    }
                )
            st.dataframe(table_data, use_container_width=True, hide_index=True)

            st.subheader("Eşleşen Maç Kartları")
            for lg in leagues:
                ms = [m for m in lg["matches"] if m["id"] in matched_ids]
                if not ms:
                    continue
                st.markdown(f'<div class="lg-hdr">{html.escape(lg["name"])}</div>', unsafe_allow_html=True)
                for m in ms:
                    render_match_card(m, tz, hl_map.get(m["id"]))

    with tab_all:
        q_search = st.text_input("🔎 Lig veya takım ara", placeholder="örn. Premier League, Galatasaray...")
        q_low = q_search.strip().lower()
        only_with_odds = st.checkbox("Sadece oranı olan maçları göster", value=True)
        shown = 0
        for lg in leagues:
            lg_match = q_low in lg["name"].lower() if q_low else True
            ms = []
            for m in lg["matches"]:
                if only_with_odds and not m.get("odds"):
                    continue
                if q_low and not lg_match:
                    if q_low not in m["home"].lower() and q_low not in m["away"].lower():
                        continue
                ms.append(m)
            if not ms:
                continue
            st.markdown(f'<div class="lg-hdr">{html.escape(lg["name"])} ({len(ms)})</div>', unsafe_allow_html=True)
            for m in ms:
                render_match_card(m, tz, hl_map.get(m["id"]))
                shown += 1
        if shown == 0:
            st.info("Arama kriterine uygun maç bulunamadı.")


if __name__ == "__main__":
    main()
