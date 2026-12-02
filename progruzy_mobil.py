#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PROGRUZY MOBİL — Futbol Oran Hareketleri, PPG Formu ve 11 Canlı Strateji Paneli
Streamlit Cloud / Mobil Tarayıcı Sürümü (Türkçe)

Gereksinim: yalnızca `streamlit` (standart Python kütüphaneleri ile çalışır).
Çalıştırma: streamlit run progruzy_mobil.py
"""

import csv
import datetime as dt
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import streamlit as st

# ========================================================== AYARLAR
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
    "timezone": 3,  # Türkiye (GMT+3)
    "stats_feed": "{host}/df_st_1_{mid}",
    "h2h_feed": "{host}/df_hh_1_{mid}",
    "table_feeds": [
        "{host}/to_{zc}_{ze}_{n}",
        "{host}/to_{zee}_{ze}_{n}",
        "{host}/to_{ze}_{zc}_{n}",
        "{host}/to_{zb}_{ze}_{n}",
    ],
    "sport_id": 1,  # Futbol
}

MARKET_FILTERS = {
    "Tüm Marketler": None,
    "1X2 (Maç Sonucu)": ["1X2"],
    "Alt / Üst (Toplam Gol)": ["TOTAL"],
    "Asya Handikap": ["HC"],
    "KG Var / Yok": ["BTTS"],
}

MARKET_NAME = {
    "1X2": "1X2",
    "TOTAL": "Alt/Üst",
    "HC": "Handikap",
    "BTTS": "KG Var/Yok",
}

OUTCOME_NAME = {
    "1X2": ["MS 1", "MS X", "MS 2"],
    "BTTS": ["KG Var", "KG Yok"],
    "TOTAL": ["Üst", "Alt"],
    "HC": ["Ev", "Dep"],
}

WEEKDAYS_TR = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]

STRATEGY_META = [
    ("IT_h", "Ev Sahibi Golü (Baskı)"),
    ("IT_a", "Deplasman Golü (Baskı)"),
    ("BTTS", "Karşılıklı Gol (KG Var)"),
    ("TB_EARLY", "2.5 Üst (Erken Tempo)"),
    ("TB_LATE", "2.5 Üst (Geç Tempo)"),
    ("GOAL00", "0-0'da Geç Gol (0.5 Üst)"),
    ("FAV_h", "Ev Favorisi Baskısı (1X)"),
    ("FAV_a", "Dep Favorisi Baskısı (X2)"),
    ("RED_h", "Kırmızı Kart — Ev Üstün"),
    ("RED_a", "Kırmızı Kart — Dep Üstün"),
    ("LATE", "Son Dakika Golü (70–84')"),
    ("UNDER", "Kısır Maç (Alt)"),
    ("HT00", "Devre 0-0 (2. Yarı Gol)"),
    ("H1GOAL", "İlk Yarı Golü (İY 0.5 Üst)"),
]

SIG_MIN = 65
SCOPES = ("overall", "home", "away")
SEP_FIELD, SEP_KV = "\u00ac", "\u00f7"

STAT_ALIASES = {
    "poss": ("ball possession", "possession", "владение мячом"),
    "shots": ("total shots", "shots", "удары", "всего ударов"),
    "sot": ("shots on target", "shots on goal", "удары в створ", "удары в створ ворот"),
    "corn": ("corner kicks", "corners", "угловые"),
    "yc": ("yellow cards", "жёлтые карточки", "желтые карточки"),
    "da": ("dangerous attacks", "опасные атаки"),
    "xg": ("expected goals (xg)", "expected goals", "xg", "ожидаемые голы (xg)"),
    "rc": ("red cards", "красные карточки"),
}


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


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _num_stat(v):
    try:
        return float(str(v).replace("%", "").replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def fmt_time(ts, tz):
    if not ts:
        return "--:--"
    t = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc) + dt.timedelta(hours=float(tz))
    return t.strftime("%H:%M")


def today_in_tz(tz):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=float(tz))).date()


def norm_team(s):
    return re.sub(r"[^0-9a-zа-яёçğıöşü]+", "", (s or "").lower())


def ppg_value(pair):
    return pair[0] / pair[1] if pair and pair[1] else None


def ppg_color(v):
    if v is None:
        return "#475569"
    return "#16a34a" if v >= 1.8 else ("#d97706" if v >= 1.2 else "#dc2626")


def ppg_badge_html(m, side, mode="ven"):
    if mode == "off":
        return ""
    d = (m.get("ppg") or {}).get(side) or {}
    pr = d.get(mode) or d.get("all")
    v = ppg_value(pr)
    if v is None:
        return '<span class="ppg-badge" style="background:#334155;">—</span>'
    col = ppg_color(v)
    tip = f"{pr[0]}/{pr[1]} puan"
    return f'<span class="ppg-badge" title="{tip}" style="background:{col};">{v:.2f}</span>'


def ppg_text(m, side, tag="ven"):
    d = (m.get("ppg") or {}).get(side) or {}
    v = ppg_value(d.get(tag) or d.get("all"))
    return "" if v is None else "%.2f" % v


def result_text(m):
    if m.get("status") == "1" or m.get("hs") is None or m.get("as") is None:
        return "Başlamadı"
    t = "%d:%d" % (m["hs"], m["as"])
    return t + (" (Canlı)" if m.get("status") == "2" else "")


def default_line(lines):
    if not lines:
        return None
    return min(lines, key=lambda ln: (abs(lines[ln][0][1] - lines[ln][1][1]), abs(num(ln) or 0)))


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
    for sec in (raw or "").split("~"):
        f = parse_fields(sec)
        if "ZA" in f:
            cur = {
                "name": f["ZA"],
                "matches": [],
                "ids": {k.lower(): f.get(k, "") for k in ("ZC", "ZE", "ZEE", "ZB")},
            }
            leagues.append(cur)
            continue
        if "AA" in f and cur is not None and f.get("AE"):
            cur["matches"].append(
                {
                    "id": f["AA"],
                    "ts": _int(f.get("AD")) or 0,
                    "status": f.get("AB", "1"),
                    "home": f.get("AE", ""),
                    "away": f.get("AF", ""),
                    "hs": _int(f.get("AG")),
                    "as": _int(f.get("AH")),
                    "odds": {},
                    "ao": _int(f.get("AO")),
                    "ac": f.get("AC"),
                }
            )
    return [lg for lg in leagues if lg["matches"]]


def scope_rank(scope):
    sc = (scope or "").upper()
    if any(w in sc for w in ("HALF", "QUARTER", "PERIOD", "INNING")):
        return 99
    order = ["FULL_TIME", "FULL_TIME_INCLUDING_OVERTIME", "FULL_TIME_INCLUDING_OT", "REGULAR_TIME"]
    return order.index(sc) if sc in order else 50


def _pair(e):
    v = num(e.get("value"))
    if v is None:
        return None
    o = num(e.get("opening"))
    return [o if o is not None else v, v]


def _line_of(e):
    h = e.get("handicap")
    if isinstance(h, dict):
        h = h.get("value")
    return fmt_line(h) if h not in (None, "") else None


def _by_selection(ents, names):
    out = [None] * len(names)
    for e in ents:
        sel = str(e.get("selection") or "").strip().upper()
        for i, ns in enumerate(names):
            if sel in ns and out[i] is None:
                out[i] = _pair(e)
                break
    return out if all(out) else None


def _group_lines(entries, first, second):
    groups = {}
    for e in entries:
        ln, p = _line_of(e), _pair(e)
        if ln is None or p is None:
            continue
        sel = (e.get("selection") or "").upper()
        g = groups.setdefault(ln, [None, None, []])
        if sel in first:
            g[0] = p
        elif sel in second:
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


def parse_odds(js, pref_ids=()):
    ev = ((js or {}).get("data") or {}).get("findOddsByEventId") or {}
    items = ev.get("odds") or []
    if not items:
        return {}, {}
    by_bk = {}
    for it in items:
        by_bk.setdefault(str(it.get("bookmakerId")), []).append(it)
    bk = next((str(p) for p in pref_ids if str(p) in by_bk), None) or max(by_bk, key=lambda k: len(by_bk[k]))
    names = {}
    for b in ((ev.get("settings") or {}).get("bookmakers") or []):
        inner = b.get("bookmaker") or {}
        if inner.get("id") is not None:
            names[str(inner["id"])] = inner.get("name")
    best = {}

    def put(key, rank, data):
        if data and (key not in best or rank < best[key][0]):
            best[key] = (rank, data)

    for it in by_bk[bk]:
        bt = (it.get("bettingType") or "").upper()
        sc = it.get("bettingScope") or ""
        ents = it.get("odds") or []
        if bt == "HOME_DRAW_AWAY" and len(ents) >= 3:
            ps = _by_selection(ents, [("HOME", "1"), ("DRAW", "X"), ("AWAY", "2")])
            if ps is None:
                raw3 = [_pair(e) for e in ents[:3]]
                ps = [raw3[0], raw3[2], raw3[1]] if all(raw3) else None
            if ps:
                put("1X2", scope_rank(sc), ps)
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
                put("BTTS", scope_rank(sc), [yes, no])
        elif bt == "OVER_UNDER":
            put("TOTAL", scope_rank(sc), _group_lines(ents, ("OVER",), ("UNDER",)))
        elif bt in ("ASIAN_HANDICAP", "HANDICAP"):
            put("HC", scope_rank(sc), _group_lines(ents, ("HOME", "1"), ("AWAY", "2")))
    odds = {k: v[1] for k, v in best.items()}
    return odds, {"bookmaker": names.get(bk, bk)}


def parse_table_feed(raw):
    rows = {}
    for sec in (raw or "").split("~"):
        f = parse_fields(sec)
        if len(f) < 4:
            continue
        vals = list(f.items())
        name = next((f[k] for k in ("TN", "TNM", "TEAM") if f.get(k)), None)
        mp, pts = _int(f.get("TM")), _int(f.get("TP"))
        w = d = l = gf = ga = None
        gi = next((i for i, (_, v) in enumerate(vals) if re.fullmatch(r"\d+:\d+", v.strip())), None)
        if gi is not None:
            gf, ga = (int(x) for x in vals[gi][1].strip().split(":"))
            ints = [int(v) for _, v in vals[:gi] if re.fullmatch(r"\d+", v.strip())]
            if len(ints) >= 4:
                if mp is None:
                    mp = ints[-4]
                w, d, l = ints[-3:]
            if pts is None:
                for _, v in vals[gi + 1 :]:
                    if re.fullmatch(r"\d+", v.strip()):
                        pts = int(v)
                        break
        if name is None and gi is not None:
            for k, v in vals[:gi]:
                if re.search(r"[^\W\d_]", v) and "/" not in v and not re.fullmatch(r"[A-Za-z0-9]{8}", v):
                    name = v
                    break
        if name and mp and pts is not None:
            rows[norm_team(name)] = {
                "name": name,
                "pts": pts,
                "mp": mp,
                "w": w,
                "d": d,
                "l": l,
                "gf": gf,
                "ga": ga,
                "pos": len(rows) + 1,
            }
    return rows


def find_team(rows, name):
    n = norm_team(name)
    if n in rows:
        return rows[n]
    cand = [v for k, v in rows.items() if n and (n in k or k in n)]
    return cand[0] if len(cand) == 1 else None


def parse_stats_feed(raw):
    periods, cur = [], None
    for sec in (raw or "").split("~"):
        f = parse_fields(sec)
        if "SE" in f:
            cur = [f["SE"], []]
            periods.append(cur)
        if "SG" in f and ("SH" in f or "SI" in f):
            if cur is None:
                cur = ["Match", []]
                periods.append(cur)
            cur[1].append([f["SG"], f.get("SH", ""), f.get("SI", "")])
    return [(n, r) for n, r in periods if r]


def parse_h2h_feed(raw):
    groups, cur = [], None
    for sec in (raw or "").split("~"):
        f = parse_fields(sec)
        if not f:
            continue
        has_row = any(k in f for k in ("KC", "KJ", "KK")) or any(
            re.fullmatch(r"1\d{9}", v) for v in f.values()
        )
        if "KB" in f and not has_row:
            cur = {"title": f["KB"], "rows": []}
            groups.append(cur)
            continue
        if not has_row:
            continue
        if cur is None:
            cur = {"title": f.get("KB", ""), "rows": []}
            groups.append(cur)
        vals = [v for v in f.values() if v]
        ts = next((int(v) for v in f.values() if re.fullmatch(r"1\d{9}", v)), None)
        score = next((re.sub(r"\s", "", v) for v in vals if re.fullmatch(r"\d+\s*[:\-]\s*\d+", v)), None)
        home, away = f.get("KJ") or f.get("FH"), f.get("KK") or f.get("FK")
        league = f.get("KF") or f.get("KG") or f.get("KH") or ""
        cur["rows"].append(
            {
                "ts": ts,
                "home": home,
                "away": away,
                "score": score,
                "league": league,
                "raw": [v for v in vals if not re.fullmatch(r"[A-Za-z0-9]{8}", v)][:8],
            }
        )
    return [g for g in groups if g["rows"]]


def extract_last(home, away, groups):
    out = {}
    for g in groups or []:
        tl = g["title"].lower()
        if not ("last" in tl or "послед" in tl):
            continue
        side = next(
            (
                sd
                for sd, name in (("h", home), ("a", away))
                if norm_team(name) and norm_team(name) in norm_team(g["title"])
            ),
            None,
        )
        if side is None or side in out:
            continue
        focus = home if side == "h" else away
        rows = sorted(
            [r for r in g["rows"] if r.get("score") and r.get("home") and r.get("away")],
            key=lambda r: -(r.get("ts") or 0),
        )
        res = []
        for r in rows[:6]:
            try:
                a, b = (int(x) for x in re.split(r"[:\-]", r["score"]))
            except ValueError:
                continue
            nf, nh = norm_team(focus), norm_team(r["home"])
            res.append([a, b] if (nf and nh and (nf in nh or nh in nf)) else [b, a])
        if res:
            out[side] = res
    return out or None


def row_result_tr(row, focus):
    sc = row.get("score")
    if not sc:
        return None
    try:
        a, b = (int(x) for x in re.split(r"[:\-]", sc))
    except ValueError:
        return None
    nf, nh, na = norm_team(focus), norm_team(row.get("home") or ""), norm_team(row.get("away") or "")
    if nf and nh and (nf in nh or nh in nf):
        d = a - b
    elif nf and na and (nf in na or na in nf):
        d = b - a
    else:
        return None
    return "G" if d > 0 else ("B" if d == 0 else "M")


# ========================================================== AĞ İSTEKLERİ
def http_get(url, headers=None, timeout=16):
    h = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://www.flashscore.com/",
        "Origin": "https://www.flashscore.com",
    }
    h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_feed(cfg, day, tz):
    tzp = int(tz) if float(tz) == int(tz) else tz
    url = "%s/f_%d_%d_%s_%s_1" % (cfg["feed_host"], cfg["sport_id"], day, tzp, cfg["lang"])
    return http_get(url, {"x-fsign": cfg["fsign"]})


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
    for i in range(3):
        try:
            return json.loads(http_get(url, {"x-fsign": cfg["fsign"]}, timeout=12))
        except Exception as e:
            last = e
            time.sleep(0.5 * (i + 1))
    raise RuntimeError(str(last))


def snap_odds(odds):
    out = {}
    for mk, val in (odds or {}).items():
        if isinstance(val, dict):
            out[mk] = {ln: [p[1] for p in pair] for ln, pair in val.items()}
        else:
            out[mk] = [p[1] for p in val]
    return out


def get_odds(cfg, m):
    try:
        odds = parse_odds(fetch_odds_raw(cfg, m["id"]), cfg["bookmaker_ids"])[0]
    except Exception:
        m["oerr"] = True
        return False
    m["odds"] = odds
    m.pop("oerr", None)
    if m.get("status", "1") == "1":
        m["close"] = snap_odds(odds)
    return True


def fetch_stats(cfg, mid):
    url = cfg["stats_feed"].format(host=cfg["feed_host"], mid=mid)
    return parse_stats_feed(http_get(url, {"x-fsign": cfg["fsign"]}, timeout=12))


def fetch_h2h(cfg, mid):
    url = cfg["h2h_feed"].format(host=cfg["feed_host"], mid=mid)
    return parse_h2h_feed(http_get(url, {"x-fsign": cfg["fsign"]}, timeout=12))


def table_urls(cfg, lg, mid, scope):
    ids = dict(lg.get("ids") or {})
    ids["mid"] = mid
    out = []
    for i, tpl in enumerate(cfg["table_feeds"]):
        used = [k for k in ("zc", "ze", "zee", "zb", "mid") if "{%s}" % k in tpl]
        if any(not ids.get(k) for k in used):
            continue
        out.append(
            (
                i,
                tpl.format(
                    host=cfg["feed_host"],
                    scope=scope,
                    n=SCOPES.index(scope) + 1,
                    **{k: ids.get(k, "") for k in ("zc", "ze", "zee", "zb", "mid")},
                ),
            )
        )
    return out


def fetch_league_tables(cfg, lg):
    if not lg.get("matches"):
        return {}
    mid = lg["matches"][0]["id"]
    ok = cfg.get("_table_ok")
    order = sorted(table_urls(cfg, lg, mid, "overall"), key=lambda t: 0 if t[0] == ok else 1)
    for idx, url0 in order:
        try:
            overall = parse_table_feed(http_get(url0, {"x-fsign": cfg["fsign"]}, timeout=12))
        except Exception:
            continue
        if not overall:
            continue
        got = {"overall": overall}
        for scope in ("home", "away"):
            url = next((u for i, u in table_urls(cfg, lg, mid, scope) if i == idx), None)
            try:
                got[scope] = parse_table_feed(http_get(url, {"x-fsign": cfg["fsign"]}, timeout=12)) if url else {}
            except Exception:
                got[scope] = {}
        cfg["_table_ok"] = idx
        return got
    return {}


def attach_form(lg, tables):
    n = 0
    n_teams = len(tables.get("overall") or {})
    for m in lg["matches"]:
        ppg, tpos, tctx = {}, {}, {}
        for side, team, venue in (("h", m["home"], "home"), ("a", m["away"], "away")):
            d, c = {}, {}
            for tag, scope in (("all", "overall"), ("ven", venue)):
                r = find_team(tables.get(scope) or {}, team)
                if r:
                    d[tag] = [r["pts"], r["mp"]]
                    if tag == "all" and r.get("pos"):
                        tpos[side] = r["pos"]
                    if r.get("gf") is not None and r.get("ga") is not None and r["mp"]:
                        c[tag] = [round(r["gf"] / r["mp"], 2), round(r["ga"] / r["mp"], 2), r["mp"]]
            if d:
                ppg[side] = d
            if c:
                tctx[side] = c
        if ppg:
            m["ppg"], m["tpos"], m["tctx"], m["nteams"] = ppg, tpos, tctx, n_teams
            n += 1
    return n


# ========================================================== DAKİKA VE İSTATİSTİK
def stat_get(stats, key):
    al = STAT_ALIASES[key]
    for n, h, a in stats or []:
        if n.strip().lower() in al:
            return h, a
    return None


def sv(m, key):
    v = stat_get(m.get("stats"), key)
    if not v:
        return None
    a, b = _num_stat(v[0]), _num_stat(v[1])
    return None if a is None or b is None else (a, b)


def match_minute(m, now=None):
    if m.get("status") != "2":
        return None, ""
    now = now or time.time()
    e = (now - (m.get("ts") or now)) / 60.0
    if e < 0:
        est_n, est_t = 1, "1'"
    elif e <= 45:
        est_n = int(e) + 1
        est_t = "%d'" % est_n
    elif e <= 48:
        est_n, est_t = 45, "45+'"
    elif e <= 62:
        est_n, est_t = 45, "DEVRE"
    else:
        est_n = int(e - 15) + 1
        est_t = "%d'" % est_n if est_n <= 90 else "90+'"
        est_n = min(est_n, 91)
    ao, ac = m.get("ao"), str(m.get("ac") or "")
    if ao and ac and ao <= now:
        if ac == "38" and 40 <= est_n <= 52:
            return 45, "DEVRE"
        cand = int((now - ao) / 60) + 1 if ac == "12" else (int((now - ao) / 60) + 46 if ac == "13" else None)
        if cand is not None and abs(cand - est_n) <= 8:
            return min(cand, 91), ("%d'" % cand) if cand <= 90 else "90+'"
    return est_n, est_t


# ========================================================== 11 CANLI FUTBOL STRATEJİSİ
def _avg(ctx, side, which):
    c = (ctx or {}).get(side) or {}
    v = c.get("ven") or c.get("all")
    return v[which] if v else None


def _acc():
    return {"ws": 0, "wo": 0, "checks": []}


def _add(acc, ok, text, w):
    acc["checks"].append((ok, text))
    if ok is not None:
        acc["ws"] += w
        acc["wo"] += w if ok else 0


def _strength(acc):
    return int(round(100.0 * acc["wo"] / acc["ws"])) if acc["ws"] else 0


def _exp_total(ctx):
    hg, hc, ag, ac_ = _avg(ctx, "h", 0), _avg(ctx, "h", 1), _avg(ctx, "a", 0), _avg(ctx, "a", 1)
    if None in (hg, hc, ag, ac_):
        return None
    return (hg + ac_) / 2.0 + (ag + hc) / 2.0


def _pressure(shots, sot, da, corn, i, o):
    crit = []
    if shots:
        tot = shots[0] + shots[1]
        crit.append((shots[i] >= 6 and tot and shots[i] / tot >= 0.6, "Şut %d-%d" % (shots[i], shots[o])))
    if sot:
        crit.append((sot[i] >= 3 or (sot[i] >= 2 and sot[i] >= 2 * sot[o]), "İsabetli %d-%d" % (sot[i], sot[o])))
    if da:
        tot = da[0] + da[1]
        crit.append((bool(tot) and da[i] / tot >= 0.62, "Tehlikeli Atak %d-%d" % (da[i], da[o])))
    if corn:
        crit.append((corn[i] >= 4 and corn[i] > corn[o], "Korner %d-%d" % (corn[i], corn[o])))
    need = 2 if len(crit) <= 3 else 3
    ok = len(crit) >= 2 and sum(1 for k, _ in crit if k) >= need
    txt = "Baskı (en az %d/%d): %s" % (
        need,
        len(crit),
        ", ".join(("✓ " if k else "✗ ") + t for k, t in crit) if crit else "veri yok",
    )
    return ok, txt, len(crit)


def fav_side(m):
    p = (m.get("odds") or {}).get("1X2")
    if not p or len(p) < 3:
        return None
    h, a = p[0][0], p[2][0]
    if h <= 1.85 and a >= h * 1.5:
        return "h"
    if a <= 1.85 and h >= a * 1.5:
        return "a"
    return None


def sig_stars(strength):
    return "★★★" if strength >= 85 else ("★★" if strength >= 75 else "★")


def evaluate_signals(m, now=None):
    """Orijinal 11 canlı futbol stratejisini birebir ağırlık ve eşiklerle hesaplar."""
    if m.get("status") != "2" or not m.get("stats"):
        return []
    mn, _t = match_minute(m, now)
    if mn is None:
        return []
    hs, as_ = m.get("hs") or 0, m.get("as") or 0
    total = hs + as_
    shots, sot, corn, da = (sv(m, k) for k in ("shots", "sot", "corn", "da"))
    ctx, last = m.get("tctx"), m.get("last")
    nt, tpos = m.get("nteams"), m.get("tpos") or {}
    out = []

    def pair(v, i, o):
        return "%d-%d" % (v[i], v[o])

    # ---- 1. Bireysel Toplam (Ev / Dep baskı kuruyor, rakip gol yiyor)
    for side, i in (("h", 0), ("a", 1)):
        o, osd = 1 - i, ("a" if side == "h" else "h")
        name = m["home"] if side == "h" else m["away"]
        goals, og = (hs, as_)[i], (hs, as_)[o]
        gate = (
            25 <= mn <= 75 and goals <= 1 and og - goals < 2,
            "Dakika 25–75 (şu an %d'), takım ≤1 gol atmış ve 2+ farkla geride değil" % mn,
        )
        acc = _acc()
        p_ok, ptxt, n_c = _pressure(shots, sot, da, corn, i, o)
        _add(acc, p_ok if n_c >= 2 else None, ptxt, 45)
        pos = tpos.get(side)
        _add(
            acc,
            (pos <= nt - 3) if (pos and nt) else None,
            "Lig sırası: %s (son 3'te olmamalı)" % (("%d/%d" % (pos, nt)) if pos and nt else "yok"),
            10,
        )
        gf = _avg(ctx, side, 0)
        _add(
            acc,
            (gf >= 1.0) if gf is not None else None,
            "Maç başı attığı gol: %s (≥1.00)" % ("%.2f" % gf if gf is not None else "yok"),
            10,
        )
        ga = _avg(ctx, osd, 1)
        cn = None
        if last and last.get(osd) and len(last[osd]) >= 4:
            rows = last[osd][:5]
            cn = (sum(1 for a, b in rows if b > 0), len(rows))
        if ga is not None:
            _add(acc, ga >= 1.3, "Rakibin yediği gol ort.: %.2f (≥1.30)" % ga, 25)
        elif cn:
            _add(acc, cn[0] >= 4, "Rakip son %d maçın %d'inde gol yedi" % (cn[1], cn[0]), 25)
        else:
            _add(acc, None, "Rakip savunma verisi: yok", 25)
        if last and last.get(side):
            rows = last[side][:5]
            f = sum(1 for a, b in rows if a == 0)
            _add(
                acc,
                True if f >= 2 else None,
                "Golsüz seri: son %d maçın %d'inde gol atamadı%s"
                % (len(rows), f, "" if f >= 2 else " (seri yok)"),
                10,
            )
        st_ = _strength(acc)
        trig = gate[0] and p_ok and acc["ws"] >= 70 and st_ >= SIG_MIN
        out.append(
            {
                "code": "IT_" + side,
                "kind": "IT",
                "side": side,
                "base": goals,
                "name": "Ev Sahibi Golü (Baskı)" if side == "h" else "Deplasman Golü (Baskı)",
                "pick": "%s %s Üst (%s)" % ("Ev" if side == "h" else "Dep", "0.5" if goals == 0 else "1.5", name),
                "triggered": trig,
                "strength": st_,
                "gate": gate,
                "checks": acc["checks"],
            }
        )

    # ---- 2. Karşılıklı Gol (KG Var)
    gate = (20 <= mn <= 60 and total <= 1, "Dakika 20–60 (şu an %d'), skor 0-0 veya 1-0/0-1" % mn)
    acc = _acc()
    act = None
    if shots and sot:
        tot = shots[0] + shots[1]
        if total == 0:
            act = (
                tot >= max(8, 0.3 * mn) and min(shots) >= 3 and min(sot) >= 1,
                "İki taraf aktif: şut %d-%d (toplam ≥%d, en az 3+), isabetli %d-%d (1+)"
                % (shots[0], shots[1], max(8, 0.3 * mn), sot[0], sot[1]),
            )
        else:
            tr = 0 if hs == 0 else 1
            act = (
                shots[tr] >= 4 and sot[tr] >= 2,
                "Gerideki takım baskılı: şut %d (≥4), isabetli %d (≥2)" % (shots[tr], sot[tr]),
            )
    _add(acc, act[0] if act else None, act[1] if act else "Aktivite verisi: yok", 50)
    gas = [_avg(ctx, "h", 1), _avg(ctx, "a", 1)]
    gfs = [_avg(ctx, "h", 0), _avg(ctx, "a", 0)]
    _add(
        acc,
        (min(gas) >= 1.0) if None not in gas else None,
        "Yedikleri gol ort.: %s (ikisi ≥1.00)" % (" / ".join("%.2f" % x for x in gas) if None not in gas else "yok"),
        25,
    )
    _add(
        acc,
        (min(gfs) >= 1.0) if None not in gfs else None,
        "Attıkları gol ort.: %s (ikisi ≥1.00)" % (" / ".join("%.2f" % x for x in gfs) if None not in gfs else "yok"),
        25,
    )
    st_ = _strength(acc)
    trig = gate[0] and bool(act and act[0]) and acc["ws"] >= 75 and st_ >= SIG_MIN
    out.append(
        {
            "code": "BTTS",
            "kind": "BTTS",
            "side": None,
            "base": 0,
            "name": "Karşılıklı Gol (KG Var)",
            "pick": "KG Var",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    exp = _exp_total(ctx)
    exp_txt = "%.2f" % exp if exp is not None else "yok"

    # ---- 3. 2.5 Üst (Erken Tempo)
    gate = (20 <= mn <= 40 and total <= 1, "Dakika 20–40 (şu an %d'), toplam gol ≤1" % mn)
    acc = _acc()
    if shots and sot:
        tot, st_tot = shots[0] + shots[1], sot[0] + sot[1]
        _add(acc, tot >= max(8, 0.35 * mn), "Tempo: toplam şut %d (≥%d)" % (tot, max(8, 0.35 * mn)), 40)
        need_s = 3 if total == 0 else 4
        _add(acc, st_tot >= need_s, "Toplam isabetli şut: %d (≥%d)" % (st_tot, need_s), 20)
        _add(acc, min(shots) >= 3, "İki takım da hücumda: şut %d-%d (3+)" % (shots[0], shots[1]), 10)
    else:
        _add(acc, None, "Tempo verisi: yok", 40)
    _add(acc, (exp >= 2.6) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.60)" % exp_txt, 30)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 70 and st_ >= 70 and all(ok for ok, _ in acc["checks"][:2] if ok is not None)
    out.append(
        {
            "code": "TB_EARLY",
            "kind": "TB25",
            "side": None,
            "base": 0,
            "name": "2.5 Üst (Erken Tempo)",
            "pick": "2.5 Üst",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    # ---- 4. 2.5 Üst (Geç Tempo)
    gate = (55 <= mn <= 72 and total == 2, "Dakika 55–72 (şu an %d'), maçta tam 2 gol var" % mn)
    acc = _acc()
    if shots and sot:
        tot, st_tot = shots[0] + shots[1], sot[0] + sot[1]
        _add(acc, tot >= 14, "Toplam şut: %d (≥14)" % tot, 35)
        _add(acc, st_tot >= 5, "Toplam isabetli şut: %d (≥5)" % st_tot, 35)
        if hs != as_:
            tr = 0 if hs < as_ else 1
            _add(acc, shots[tr] >= 6, "Gerideki takım baskısı: şut %d (≥6)" % shots[tr], 15)
        else:
            _add(acc, min(shots) >= 5, "İki tarafta tempo: şut %d-%d (5+)" % (shots[0], shots[1]), 15)
    else:
        _add(acc, None, "Tempo verisi: yok", 35)
    _add(acc, (exp >= 2.4) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.40)" % exp_txt, 15)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 70 and st_ >= 70
    out.append(
        {
            "code": "TB_LATE",
            "kind": "TB25",
            "side": None,
            "base": 0,
            "name": "2.5 Üst (Geç Tempo)",
            "pick": "2.5 Üst",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    # ---- 5. 0-0'da Geç Gol
    gate = (55 <= mn <= 78 and total == 0, "Dakika 55–78 (şu an %d'), skor 0-0" % mn)
    acc = _acc()
    if shots and sot:
        tot, st_tot = shots[0] + shots[1], sot[0] + sot[1]
        _add(acc, tot >= 14 or st_tot >= 6, "Toplam şut %d (≥14) veya isabetli %d (≥6)" % (tot, st_tot), 50)
        _add(acc, st_tot >= 4, "Toplam isabetli şut: %d (≥4)" % st_tot, 30)
    else:
        _add(acc, None, "Tempo verisi: yok", 50)
    _add(acc, (exp >= 2.2) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.20)" % exp_txt, 20)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 80 and st_ >= 75
    out.append(
        {
            "code": "GOAL00",
            "kind": "GOAL",
            "side": None,
            "base": 0,
            "name": "0-0'da Geç Gol (0.5 Üst)",
            "pick": "0.5 Üst (Gol Olur)",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    rc = sv(m, "rc")
    fav = fav_side(m)
    sot_tot = (sot[0] + sot[1]) if sot else None
    sh_tot = (shots[0] + shots[1]) if shots else None

    # ---- 6. Favori Baskısı (1X / X2)
    for side, i in (("h", 0), ("a", 1)):
        if fav != side:
            continue
        o, osd = 1 - i, ("a" if side == "h" else "h")
        name = m["home"] if side == "h" else m["away"]
        fg, og = (hs, as_)[i], (hs, as_)[o]
        gate = (
            20 <= mn <= 78 and fg <= og and og - fg <= 1,
            "Dakika 20–78 (şu an %d'), favori önde değil ve en fazla 1 fark geride" % mn,
        )
        acc = _acc()
        p_ok, ptxt, n_c = _pressure(shots, sot, da, corn, i, o)
        _add(acc, p_ok if n_c >= 2 else None, ptxt, 50)
        op = (m.get("odds") or {}).get("1X2")
        _add(acc, True, "Açılış oranına göre favori: %.2f" % op[0 if side == "h" else 2][0], 15)
        pf, po = tpos.get(side), tpos.get(osd)
        _add(
            acc,
            (pf < po) if (pf and po) else None,
            "Puan sırası: favori %s, rakip %s" % (pf or "yok", po or "yok"),
            15,
        )
        gf = _avg(ctx, side, 0)
        _add(
            acc,
            (gf >= 1.2) if gf is not None else None,
            "Favori gol ort.: %s (≥1.20)" % ("%.2f" % gf if gf is not None else "yok"),
            20,
        )
        st_ = _strength(acc)
        trig = gate[0] and p_ok and acc["ws"] >= 65 and st_ >= SIG_MIN
        out.append(
            {
                "code": "FAV_" + side,
                "kind": "NOLOSE",
                "side": side,
                "base": 0,
                "name": "Ev Favorisi Baskısı (1X)" if side == "h" else "Dep Favorisi Baskısı (X2)",
                "pick": "%s Kaybetmez (%s)" % ("1X" if side == "h" else "X2", name),
                "triggered": trig,
                "strength": st_,
                "gate": gate,
                "checks": acc["checks"],
            }
        )

    # ---- 7. Rakipte Kırmızı Kart
    if rc and rc[0] != rc[1]:
        side = "a" if rc[0] > rc[1] else "h"
        i = 0 if side == "h" else 1
        o, osd = 1 - i, ("a" if side == "h" else "h")
        name = m["home"] if side == "h" else m["away"]
        goals, og = (hs, as_)[i], (hs, as_)[o]
        gate = (
            15 <= mn <= 75 and goals <= 1 and og - goals < 2,
            "Dakika 15–75 (şu an %d'), kırmızı kart (%d-%d), takım ≤1 gol atmış" % (mn, rc[0], rc[1]),
        )
        acc = _acc()
        p_ok, ptxt, n_c = _pressure(shots, sot, da, corn, i, o)
        _add(acc, p_ok if n_c >= 2 else None, ptxt, 50)
        ga = _avg(ctx, osd, 1)
        _add(
            acc,
            (ga >= 1.1) if ga is not None else None,
            "Rakip yediği gol ort.: %s (≥1.10)" % ("%.2f" % ga if ga is not None else "yok"),
            20,
        )
        gf = _avg(ctx, side, 0)
        _add(
            acc,
            (gf >= 1.0) if gf is not None else None,
            "Takım attığı gol ort.: %s (≥1.00)" % ("%.2f" % gf if gf is not None else "yok"),
            15,
        )
        _add(acc, True, "Sayıca üstünlük (Kırmızı kart %d-%d)" % (rc[0], rc[1]), 15)
        st_ = _strength(acc)
        trig = gate[0] and p_ok and st_ >= SIG_MIN
        out.append(
            {
                "code": "RED_" + side,
                "kind": "IT",
                "side": side,
                "base": goals,
                "name": "Kırmızı Kart — Ev Üstün" if side == "h" else "Kırmızı Kart — Dep Üstün",
                "pick": "%s %s Üst (%s, 11'e 10)"
                % ("Ev" if side == "h" else "Dep", "0.5" if goals == 0 else "1.5", name),
                "triggered": trig,
                "strength": st_,
                "gate": gate,
                "checks": acc["checks"],
            }
        )

    # ---- 8. Son Dakika Golü (70–84')
    diff = hs - as_
    gate = (70 <= mn <= 84 and abs(diff) <= 1, "Dakika 70–84 (şu an %d'), skor farkı ≤1" % mn)
    acc = _acc()
    if sot and shots:
        _add(acc, sot_tot >= 6, "Toplam isabetli şut: %d (≥6)" % sot_tot, 40)
        if diff == 0:
            _add(acc, min(shots) >= 5, "İki takım da hücumda: şut %d-%d (5+)" % (shots[0], shots[1]), 30)
        else:
            tr = 0 if diff < 0 else 1
            _add(
                acc,
                sot[tr] >= 3 or shots[tr] / max(1.0, sh_tot) >= 0.55,
                "Gerideki baskılı: isabetli %d, şut %d/%d" % (sot[tr], shots[tr], sh_tot),
                30,
            )
    else:
        _add(acc, None, "Tempo verisi: yok", 40)
    if fav:
        fdiff = diff if fav == "h" else -diff
        _add(
            acc,
            fdiff <= 0,
            "Favori (%s) önde değil — gol arayacak" % (m["home"] if fav == "h" else m["away"]),
            15,
        )
    else:
        _add(acc, None, "Net favori yok", 15)
    _add(acc, (exp >= 2.2) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.20)" % exp_txt, 15)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 70 and st_ >= 70 and all(ok for ok, _ in acc["checks"][:2] if ok is not None)
    out.append(
        {
            "code": "LATE",
            "kind": "MORE",
            "side": None,
            "base": total,
            "name": "Son Dakika Golü (70–84')",
            "pick": "%d.5 Üst (Kalan Sürede Gol)" % total,
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    # ---- 9. Kısır Maç (Alt)
    gate = (55 <= mn <= 80 and total <= 1, "Dakika 55–80 (şu an %d'), toplam gol ≤1" % mn)
    acc = _acc()
    if shots and sot:
        lim = max(6, 0.18 * mn)
        _add(acc, sh_tot <= lim, "Düşük tempo: toplam şut %d (≤%d)" % (sh_tot, lim), 40)
        _add(acc, sot_tot <= 2, "Toplam isabetli şut: %d (≤2)" % sot_tot, 30)
    else:
        _add(acc, None, "Tempo verisi: yok", 40)
    _add(acc, (exp <= 2.5) if exp is not None else None, "Lig tablosu beklenen gol: %s (≤2.50)" % exp_txt, 30)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 70 and st_ >= 70 and all(ok for ok, _ in acc["checks"][:2] if ok is not None)
    line = 1 if total == 0 else 2
    out.append(
        {
            "code": "UNDER",
            "kind": "TM",
            "side": None,
            "base": 0,
            "line": line,
            "name": "Kısır Maç (Alt)",
            "pick": "%d.5 Alt" % line,
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    # ---- 10. Devre 0-0 (2. Yarı Gol)
    gate = (45 <= mn <= 54 and total == 0, "Devre arası / 2. yarı başı (şu an %d'), skor 0-0" % mn)
    acc = _acc()
    if shots and sot:
        _add(acc, sh_tot >= 10, "İlk yarı toplam şut: %d (≥10)" % sh_tot, 45)
        _add(acc, sot_tot >= 4, "Toplam isabetli şut: %d (≥4)" % sot_tot, 35)
    else:
        _add(acc, None, "Tempo verisi: yok", 45)
    _add(acc, (exp >= 2.2) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.20)" % exp_txt, 20)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 80 and st_ >= 75
    out.append(
        {
            "code": "HT00",
            "kind": "GOAL",
            "side": None,
            "base": 0,
            "name": "Devre 0-0 (2. Yarı Gol)",
            "pick": "0.5 Üst (2. Yarıda Gol)",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )

    # ---- 11. İlk Yarı Golü (İY 0.5 Üst)
    gate = (15 <= mn <= 32 and total == 0, "Dakika 15–32 (şu an %d'), skor 0-0" % mn)
    acc = _acc()
    if shots and sot:
        need = max(5, 0.3 * mn)
        _add(acc, sh_tot >= need, "Tempo: toplam şut %d (≥%d)" % (sh_tot, need), 40)
        _add(acc, sot_tot >= 2, "Toplam isabetli şut: %d (≥2)" % sot_tot, 30)
    else:
        _add(acc, None, "Tempo verisi: yok", 40)
    _add(acc, (exp >= 2.4) if exp is not None else None, "Lig tablosu beklenen gol: %s (≥2.40)" % exp_txt, 30)
    st_ = _strength(acc)
    trig = gate[0] and acc["ws"] >= 70 and st_ >= 70 and all(ok for ok, _ in acc["checks"][:2] if ok is not None)
    out.append(
        {
            "code": "H1GOAL",
            "kind": "H1",
            "side": None,
            "base": 0,
            "name": "İlk Yarı Golü (İY 0.5 Üst)",
            "pick": "İY 0.5 Üst",
            "triggered": trig,
            "strength": st_,
            "gate": gate,
            "checks": acc["checks"],
        }
    )
    return out


def active_signals(m, min_strength=65, disabled_codes=None, now=None):
    off = set(disabled_codes or [])
    return sorted(
        (
            e
            for e in evaluate_signals(m, now)
            if e["triggered"] and e["strength"] >= min_strength and e["code"] not in off
        ),
        key=lambda e: -e["strength"],
    )


def signal_result(rec, hs, as_, ht=None):
    k = rec["kind"]
    if k == "IT":
        return (hs if rec["side"] == "h" else as_) > rec["base"]
    if k == "BTTS":
        return hs >= 1 and as_ >= 1
    if k == "TB25":
        return hs + as_ >= 3
    if k == "MORE":
        return hs + as_ > rec["base"]
    if k == "NOLOSE":
        return (hs >= as_) if rec["side"] == "h" else (as_ >= hs)
    if k == "TM":
        return hs + as_ <= rec.get("line", 2)
    if k == "H1":
        return None if ht is None else (ht[0] + ht[1]) >= 1
    return hs + as_ >= 1


# ========================================================== ORAN FİLTRELERİ VE ROI
def qualifies(o, c, rise, fall):
    if rise and (rise[0] is not None or rise[1] is not None) and c > o:
        if (rise[0] is None or o <= rise[0] + 1e-9) and (rise[1] is None or c >= rise[1] - 1e-9):
            return "rise"
    if fall and (fall[0] is not None or fall[1] is not None) and c < o:
        if (fall[0] is None or o >= fall[0] - 1e-9) and (fall[1] is None or c <= fall[1] + 1e-9):
            return "fall"
    return None


def iter_cells(odds, markets=None):
    for mk, val in (odds or {}).items():
        if markets is not None and mk not in markets:
            continue
        if isinstance(val, dict):
            for ln in sorted(val, key=lambda s: num(s) if num(s) is not None else 0):
                for i, p in enumerate(val[ln]):
                    yield mk, ln, i, p
        else:
            for i, p in enumerate(val):
                yield mk, None, i, p


def evaluate_cell(market, line, idx, hs, as_):
    if hs is None or as_ is None:
        return None
    if market == "1X2":
        return [hs > as_, hs == as_, hs < as_][idx]
    if market == "BTTS":
        both = hs > 0 and as_ > 0
        return both if idx == 0 else (not both)
    if market in ("TOTAL", "HC"):
        L = num(line)
        if L is None:
            return None
        if market == "TOTAL":
            t = hs + as_
            return None if t == L else ((t > L) if idx == 0 else (t < L))
        if abs(L * 2 - round(L * 2)) > 1e-9:
            return None
        d = hs + L - as_
        return None if d == 0 else ((d > 0) if idx == 0 else (d < 0))
    return None


def filter_odds_rows(leagues, rise=None, fall=None, markets=None, tz=3, min_cur_odds=0.0):
    rows = []
    for lg in leagues:
        for m in lg["matches"]:
            for mk, ln, i, (o, c) in iter_cells(m.get("odds"), markets):
                direction = qualifies(o, c, rise, fall)
                if not direction:
                    continue
                if min_cur_odds and c < min_cur_odds:
                    continue
                fin = m.get("status") == "3"
                won = evaluate_cell(mk, ln, i, m.get("hs"), m.get("as")) if fin else None
                rows.append(
                    {
                        "id": m["id"],
                        "Lig": lg["name"],
                        "Saat": fmt_time(m["ts"], tz),
                        "Ev Sahibi": m["home"],
                        "Deplasman": m["away"],
                        "Market": MARKET_NAME.get(mk, mk),
                        "Barem": ln or "",
                        "Seçim": OUTCOME_NAME.get(mk, ["?", "?", "?"])[i],
                        "Yön": "↑ Yükseliş" if direction == "rise" else "↓ Düşüş",
                        "Açılış": round(o, 2),
                        "Anlık": round(c, 2),
                        "Fark": round(c - o, 2),
                        "Skor": result_text(m),
                        "Sonuç": "Tuttu" if won is True else ("Yattı" if won is False else ""),
                        "won": won,
                        "Ev PPG": ppg_text(m, "h", "ven"),
                        "Dep PPG": ppg_text(m, "a", "ven"),
                    }
                )
    return rows


# ========================================================== CSV OLUŞTURUCULAR
def build_signals_csv(sig_log):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(
        [
            "Sinyal Saati",
            "Lig",
            "Ev Sahibi",
            "Deplasman",
            "Dakika",
            "Sinyal Anı Skor",
            "Önerilen Bahis",
            "Güven %",
            "Yıldız",
            "Final Skoru",
            "Durum",
            "Strateji",
            "Kod",
        ]
    )
    for r in sig_log.values():
        res_tr = {True: "Tuttu", False: "Yattı", None: "Bekliyor", "na": "N/D"}.get(r["res"], "Bekliyor")
        w.writerow(
            [
                r["t"],
                r["league"],
                r["home"],
                r["away"],
                r["minute"],
                r["score"],
                r["pick"],
                r["strength"],
                sig_stars(r["strength"]),
                r.get("final_score", ""),
                res_tr,
                r["name"],
                r["code"],
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def parse_uploaded_signals_csv(uploaded_bytes):
    text = uploaded_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text), delimiter=";")
    rows = list(reader)
    hist = {}
    for row in rows[1:]:
        if len(row) < 12:
            continue
        durum = row[10].strip().lower()
        if durum not in ("tuttu", "yattı", "да", "нет"):
            continue
        nm = row[11].strip() or row[6].strip()
        h = hist.setdefault(nm, [0, 0])
        h[0] += 1
        if durum in ("tuttu", "да"):
            h[1] += 1
    return hist


def build_odds_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(
        [
            "Lig",
            "Saat",
            "Ev Sahibi",
            "Deplasman",
            "Market",
            "Barem",
            "Seçim",
            "Yön",
            "Açılış",
            "Anlık",
            "Fark",
            "Skor",
            "Sonuç",
            "Ev PPG (İç Saha)",
            "Dep PPG (Deplasman)",
        ]
    )
    for r in rows:
        w.writerow(
            [
                r["Lig"],
                r["Saat"],
                r["Ev Sahibi"],
                r["Deplasman"],
                r["Market"],
                r["Barem"],
                r["Seçim"],
                r["Yön"],
                str(r["Açılış"]).replace(".", ","),
                str(r["Anlık"]).replace(".", ","),
                str(r["Fark"]).replace(".", ","),
                r["Skor"],
                r["Sonuç"],
                str(r["Ev PPG"]).replace(".", ","),
                str(r["Dep PPG"]).replace(".", ","),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


# ========================================================== VERİ YÜKLEYİCİLER
def load_live_only(cfg, tz, prog_cb=None):
    """Sadece şu an oynanan canlı futbol maçlarını, oranlarını, istatistiklerini, H2H ve PPG tablolarını çeker."""
    if prog_cb:
        prog_cb("Canlı futbol bülteni çekiliyor...", 0.1)
    leagues = parse_list_feed(fetch_feed(cfg, 0, tz))
    live_leagues = []
    for lg in leagues:
        ms = [m for m in lg["matches"] if m["status"] == "2"]
        if ms:
            live_leagues.append({"name": lg["name"], "ids": lg.get("ids"), "matches": ms})

    matches = [m for lg in live_leagues for m in lg["matches"]]
    if not matches:
        return [], {}

    if prog_cb:
        prog_cb(f"{len(matches)} canlı maç bulundu. Oran, istatistik ve son maçlar çekiliyor...", 0.25)

    def work_match(m):
        get_odds(cfg, m)
        try:
            per = fetch_stats(cfg, m["id"])
            if per:
                m["stats"] = per[0][1]
                m["periods"] = per
        except Exception:
            pass
        try:
            h2h = fetch_h2h(cfg, m["id"])
            if h2h:
                m["h2h"] = h2h
                last = extract_last(m["home"], m["away"], h2h)
                if last:
                    m["last"] = last
        except Exception:
            pass

    done = 0
    with ThreadPoolExecutor(max_workers=int(cfg["workers"])) as ex:
        for _ in ex.map(work_match, matches):
            done += 1
            if prog_cb:
                prog_cb(f"Canlı maç verileri: {done}/{len(matches)}", 0.25 + 0.50 * done / max(1, len(matches)))

    tables_cache = {}

    def work_table(lg):
        try:
            t = fetch_league_tables(cfg, lg)
            if t:
                attach_form(lg, t)
                tables_cache[lg["name"]] = t
        except Exception:
            pass

    if prog_cb:
        prog_cb(f"{len(live_leagues)} lig için PPG puan tabloları çekiliyor...", 0.80)
    with ThreadPoolExecutor(max_workers=int(cfg["workers"])) as ex:
        list(ex.map(work_table, live_leagues))

    if prog_cb:
        prog_cb("Canlı tarama tamamlandı!", 1.0)
    return live_leagues, tables_cache


def load_full_day(cfg, day, tz, include_tables=True, prog_cb=None):
    """Seçilen günün tüm futbol maçlarını, oranlarını ve isteğe bağlı PPG puan tablolarını çeker."""
    if prog_cb:
        prog_cb("Günün futbol bülteni çekiliyor...", 0.05)
    leagues = parse_list_feed(fetch_feed(cfg, day, tz))
    matches = [m for lg in leagues for m in lg["matches"]]
    if not matches:
        return [], {}

    done = 0

    def work_match(m):
        get_odds(cfg, m)
        if m["status"] == "2":
            try:
                per = fetch_stats(cfg, m["id"])
                if per:
                    m["stats"] = per[0][1]
                    m["periods"] = per
            except Exception:
                pass
            try:
                h2h = fetch_h2h(cfg, m["id"])
                if h2h:
                    m["h2h"] = h2h
                    last = extract_last(m["home"], m["away"], h2h)
                    if last:
                        m["last"] = last
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=int(cfg["workers"])) as ex:
        for _ in ex.map(work_match, matches):
            done += 1
            if prog_cb and (done % 5 == 0 or done == len(matches)):
                prog_cb(
                    f"Oranlar çekiliyor: {done}/{len(matches)}",
                    0.05 + (0.75 if include_tables else 0.90) * done / max(1, len(matches)),
                )

    failed = [m for m in matches if m.get("oerr")]
    if failed:
        if prog_cb:
            prog_cb(f"Yanıt alınamayan {len(failed)} maç tekrar deneniyor...", 0.82)
        with ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(lambda m: get_odds(cfg, m), failed))

    tables_cache = {}
    if include_tables and leagues:
        tdone = 0

        def work_tbl(lg):
            try:
                t = fetch_league_tables(cfg, lg)
                if t:
                    attach_form(lg, t)
                    tables_cache[lg["name"]] = t
            except Exception:
                pass

        with ThreadPoolExecutor(max_workers=int(cfg["workers"])) as ex:
            for _ in ex.map(work_tbl, leagues):
                tdone += 1
                if prog_cb and (tdone % 3 == 0 or tdone == len(leagues)):
                    prog_cb(
                        f"PPG Lig Tabloları: {tdone}/{len(leagues)}",
                        0.85 + 0.15 * tdone / max(1, len(leagues)),
                    )

    if prog_cb:
        prog_cb("Yükleme tamamlandı!", 1.0)
    return leagues, tables_cache


# ========================================================== DEMO VERİLERİ
def make_demo_data():
    now = int(time.time())
    base = int(dt.datetime.now(dt.timezone.utc).replace(hour=14, minute=0, second=0, microsecond=0).timestamp())

    def o(x, y):
        return [x, y]

    m_live1 = {
        "id": "DEMO_1",
        "ts": now - 36 * 60,  # ~37. dakika
        "status": "2",
        "home": "Arsenal",
        "away": "Brighton",
        "hs": 0,
        "as": 1,
        "odds": {
            "1X2": [o(1.45, 2.35), o(4.40, 3.60), o(7.00, 3.10)],
            "TOTAL": {"2.5": [o(1.80, 1.52), o(2.00, 2.45)]},
            "HC": {"-1": [o(2.00, 2.40), o(1.80, 1.58)]},
            "BTTS": [o(1.90, 1.55), o(1.85, 2.30)],
        },
        "tpos": {"h": 1, "a": 11},
        "ppg": {"h": {"ven": [27, 10], "all": [48, 20]}, "a": {"ven": [8, 10], "all": [24, 20]}},
        "tctx": {"h": {"ven": [2.4, 0.7, 10], "all": [2.2, 0.8, 20]}, "a": {"ven": [1.1, 1.8, 10], "all": [1.2, 1.6, 20]}},
        "nteams": 20,
        "last": {"h": [[2, 0], [0, 0], [3, 1], [0, 1], [4, 0]], "a": [[1, 2], [1, 1], [0, 2], [1, 2], [2, 1]]},
        "stats": [
            ["Expected goals (xG)", "1.64", "0.42"],
            ["Ball Possession", "66%", "34%"],
            ["Total shots", "12", "4"],
            ["Shots on target", "5", "1"],
            ["Corner Kicks", "7", "1"],
            ["Dangerous attacks", "48", "19"],
            ["Yellow Cards", "1", "2"],
            ["Red Cards", "0", "0"],
        ],
    }

    m_live2 = {
        "id": "DEMO_2",
        "ts": now - 75 * 60,  # ~61. dakika (devre 15dk çıkarılır)
        "status": "2",
        "home": "Galatasaray",
        "away": "Trabzonspor",
        "hs": 1,
        "as": 1,
        "odds": {
            "1X2": [o(1.62, 1.85), o(4.10, 3.30), o(5.10, 4.40)],
            "TOTAL": {"2.5": [o(1.68, 1.44), o(2.15, 2.65)]},
            "HC": {"-0.5": [o(1.62, 1.85), o(2.25, 1.92)]},
            "BTTS": [o(1.72, 1.01), o(2.05, 9.00)],
        },
        "tpos": {"h": 1, "a": 6},
        "ppg": {"h": {"ven": [28, 10], "all": [51, 20]}, "a": {"ven": [14, 10], "all": [33, 20]}},
        "tctx": {"h": {"ven": [2.6, 0.9, 10], "all": [2.4, 1.0, 20]}, "a": {"ven": [1.4, 1.5, 10], "all": [1.5, 1.3, 20]}},
        "nteams": 19,
        "last": {"h": [[3, 1], [2, 1], [2, 0], [3, 2], [1, 0]], "a": [[2, 2], [1, 2], [3, 1], [1, 1], [0, 2]]},
        "stats": [
            ["Expected goals (xG)", "1.95", "1.18"],
            ["Ball Possession", "59%", "41%"],
            ["Total shots", "11", "7"],
            ["Shots on target", "4", "3"],
            ["Corner Kicks", "6", "4"],
            ["Dangerous attacks", "51", "36"],
            ["Yellow Cards", "2", "3"],
            ["Red Cards", "0", "0"],
        ],
    }

    m_live3 = {
        "id": "DEMO_3",
        "ts": now - 82 * 60,  # ~68. dakika
        "status": "2",
        "home": "Getafe",
        "away": "Mallorca",
        "hs": 0,
        "as": 0,
        "odds": {
            "1X2": [o(2.55, 3.10), o(2.85, 2.05), o(3.20, 3.80)],
            "TOTAL": {"1.5": [o(1.55, 2.30), o(2.35, 1.58)], "2.5": [o(2.40, 4.50), o(1.55, 1.18)]},
            "BTTS": [o(2.25, 4.80), o(1.62, 1.16)],
        },
        "tpos": {"h": 13, "a": 14},
        "ppg": {"h": {"ven": [13, 10], "all": [22, 20]}, "a": {"ven": [9, 10], "all": [21, 20]}},
        "tctx": {"h": {"ven": [0.9, 0.8, 10], "all": [0.9, 1.0, 20]}, "a": {"ven": [0.7, 1.0, 10], "all": [0.8, 1.0, 20]}},
        "nteams": 20,
        "stats": [
            ["Expected goals (xG)", "0.31", "0.24"],
            ["Ball Possession", "48%", "52%"],
            ["Total shots", "4", "3"],
            ["Shots on target", "1", "0"],
            ["Corner Kicks", "2", "1"],
            ["Dangerous attacks", "18", "16"],
            ["Yellow Cards", "3", "2"],
            ["Red Cards", "0", "0"],
        ],
    }

    m_fin1 = {
        "id": "DEMO_4",
        "ts": base,
        "status": "3",
        "home": "Celta Vigo",
        "away": "Real Sociedad",
        "hs": 3,
        "as": 0,
        "odds": {
            "1X2": [o(2.80, 2.25), o(3.30, 3.30), o(2.65, 3.25)],
            "TOTAL": {"2.5": [o(2.68, 1.63), o(1.45, 2.43)]},
            "HC": {"-0.5": [o(2.75, 2.20), o(1.45, 1.68)]},
            "BTTS": [o(1.75, 1.68), o(2.05, 2.15)],
        },
        "tpos": {"h": 8, "a": 10},
        "ppg": {"h": {"ven": [19, 10], "all": [31, 20]}, "a": {"ven": [10, 10], "all": [27, 20]}},
    }

    m_fin2 = {
        "id": "DEMO_5",
        "ts": base + 7200,
        "status": "3",
        "home": "Liverpool",
        "away": "Manchester City",
        "hs": 1,
        "as": 2,
        "odds": {
            "1X2": [o(2.10, 2.45), o(3.60, 3.50), o(3.20, 1.91)],
            "TOTAL": {"2.5": [o(1.95, 1.68), o(1.85, 2.15)]},
            "BTTS": [o(1.65, 1.55), o(2.20, 2.35)],
        },
        "tpos": {"h": 2, "a": 3},
        "ppg": {"h": {"ven": [25, 10], "all": [44, 20]}, "a": {"ven": [21, 10], "all": [41, 20]}},
    }

    leagues = [
        {"name": "ENGLAND: Premier League", "ids": {}, "matches": [m_live1, m_fin2]},
        {"name": "TURKEY: Süper Lig", "ids": {}, "matches": [m_live2]},
        {"name": "SPAIN: LaLiga", "ids": {}, "matches": [m_live3, m_fin1]},
    ]

    # Demo tabloları & H2H
    tables = {}
    for lg in leagues:
        rows = {}
        for idx, mm in enumerate(lg["matches"]):
            for side, key in (("home", "h"), ("away", "a")):
                tname = mm[side]
                pr = (mm.get("ppg") or {}).get(key, {}).get("all", [30, 20])
                rows[norm_team(tname)] = {
                    "name": tname,
                    "pts": pr[0],
                    "mp": pr[1],
                    "w": pr[0] // 3,
                    "d": pr[0] % 3,
                    "l": max(0, pr[1] - pr[0] // 3 - pr[0] % 3),
                    "gf": pr[0] + 4,
                    "ga": max(8, 35 - pr[0] // 2),
                    "pos": (mm.get("tpos") or {}).get(key, idx + 1),
                }
        tables[lg["name"]] = {"overall": rows, "home": rows, "away": rows}

    for mm in (m_live1, m_live2, m_live3):
        mm["periods"] = [("Match", mm["stats"])]
        mm["h2h"] = [
            {
                "title": "Last matches: " + mm["home"],
                "rows": [
                    {"ts": now - 7 * 86400, "home": mm["home"], "away": "Rakip A", "score": "2:0", "league": "Lig"},
                    {"ts": now - 14 * 86400, "home": "Rakip B", "away": mm["home"], "score": "1:1", "league": "Lig"},
                    {"ts": now - 21 * 86400, "home": mm["home"], "away": "Rakip C", "score": "3:1", "league": "Lig"},
                ],
            },
            {
                "title": "Last matches: " + mm["away"],
                "rows": [
                    {"ts": now - 7 * 86400, "home": mm["away"], "away": "Rakip D", "score": "1:2", "league": "Lig"},
                    {"ts": now - 14 * 86400, "home": "Rakip E", "away": mm["away"], "score": "2:1", "league": "Lig"},
                ],
            },
            {
                "title": f"Head-to-head: {mm['home']} - {mm['away']}",
                "rows": [
                    {"ts": now - 120 * 86400, "home": mm["home"], "away": mm["away"], "score": "2:1", "league": "Lig"},
                    {"ts": now - 280 * 86400, "home": mm["away"], "away": mm["home"], "score": "1:1", "league": "Lig"},
                ],
            },
        ]
    return leagues, tables


# ========================================================== SİNYAL GÜNLÜĞÜ YÖNETİMİ
def sync_signal_log(leagues, sig_log, min_strength=65, disabled_codes=None):
    """Aktif sinyalleri kaydeder, devre arası ve maç sonu sonuçlarını günceller."""
    now = time.time()
    all_matches = {}
    new_count = 0
    for lg in leagues:
        for m in lg["matches"]:
            all_matches[m["id"]] = m
            if m["status"] != "2":
                continue
            mn, mt = match_minute(m, now)
            if not m.get("ht") and mn is not None and (mt == "DEVRE" or 46 <= mn <= 55):
                m["ht"] = [m.get("hs") or 0, m.get("as") or 0]
            for e in active_signals(m, min_strength=min_strength, disabled_codes=disabled_codes, now=now):
                key = f"{m['id']}_{e['code']}"
                if key not in sig_log:
                    sig_log[key] = {
                        "id": m["id"],
                        "code": e["code"],
                        "kind": e["kind"],
                        "side": e["side"],
                        "base": e["base"],
                        "line": e.get("line"),
                        "name": e["name"],
                        "t": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).strftime("%H:%M:%S"),
                        "league": lg["name"],
                        "home": m["home"],
                        "away": m["away"],
                        "minute": mt,
                        "score": f"{m.get('hs', 0)}:{m.get('as', 0)}",
                        "pick": e["pick"],
                        "strength": e["strength"],
                        "res": None,
                        "final_score": "",
                    }
                    new_count += 1

    # Sonuçlandırma
    for r in sig_log.values():
        m = all_matches.get(r["id"])
        if r["res"] is not None or not m:
            continue
        if r["kind"] == "H1":
            if m.get("ht"):
                r["res"] = signal_result(r, 0, 0, m["ht"])
                r["final_score"] = f"İY {m['ht'][0]}:{m['ht'][1]}"
            elif m["status"] == "3":
                r["res"] = "na"
                r["final_score"] = f"{m.get('hs')}:{m.get('as')}"
        elif m["status"] == "3" and m.get("hs") is not None and m.get("as") is not None:
            r["res"] = signal_result(r, m["hs"], m["as"])
            r["final_score"] = f"{m['hs']}:{m['as']}"
    return new_count


# ========================================================== STREAMLIT MOBİL ARAYÜZ
def inject_css():
    st.markdown(
        """
        <style>
        .stApp { background-color: #0b1220; color: #e2e8f0; }
        .block-container { padding-top: 1rem; padding-bottom: 2.5rem; max-width: 1100px; }
        .match-card {
            background: #131f33;
            border: 1px solid #24344d;
            border-radius: 12px;
            padding: 12px 14px;
            margin-bottom: 10px;
        }
        .match-card-sig {
            border-left: 4px solid #f5c542;
            background: linear-gradient(180deg, #1b2434 0%, #131f33 100%);
        }
        .league-tag {
            color: #f5c542;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.3px;
            margin-bottom: 6px;
        }
        .team-row {
            display: flex;
            justify-content: space-between;
            align-items: center;
            font-size: 0.96rem;
            font-weight: 600;
            margin: 3px 0;
        }
        .score-pill {
            background: #0b1220;
            border: 1px solid #334155;
            border-radius: 8px;
            padding: 2px 10px;
            font-weight: 800;
            color: #ffffff;
            font-size: 1rem;
        }
        .live-dot { color: #ff4d4f; font-weight: 800; font-size: 0.82rem; }
        .ppg-badge {
            display: inline-block;
            color: #ffffff;
            font-size: 0.75rem;
            font-weight: 700;
            padding: 1px 6px;
            border-radius: 6px;
            margin-left: 6px;
            min-width: 38px;
            text-align: center;
        }
        .stat-strip {
            margin-top: 8px;
            padding-top: 7px;
            border-top: 1px solid #1e293b;
            font-size: 0.80rem;
            color: #cbd5e1;
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
        }
        .stat-chip {
            background: #1e293b;
            padding: 2px 7px;
            border-radius: 6px;
        }
        .sig-box {
            margin-top: 8px;
            background: #2f2918;
            border: 1px solid #f5c542;
            border-radius: 8px;
            padding: 7px 10px;
            color: #fde68a;
            font-size: 0.88rem;
            font-weight: 700;
        }
        .odds-up { color: #22c55e; font-weight: 700; }
        .odds-down { color: #ef4444; font-weight: 700; }
        .res-g { background:#16a34a; color:#fff; padding:2px 6px; border-radius:4px; font-weight:700; margin-right:3px; font-size:0.78rem; }
        .res-b { background:#d97706; color:#fff; padding:2px 6px; border-radius:4px; font-weight:700; margin-right:3px; font-size:0.78rem; }
        .res-m { background:#dc2626; color:#fff; padding:2px 6px; border-radius:4px; font-weight:700; margin-right:3px; font-size:0.78rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def init_state():
    defaults = {
        "cfg": json.loads(json.dumps(DEFAULT_CFG)),
        "live_leagues": [],
        "day_leagues": [],
        "tables_cache": {},
        "sig_log": {},
        "uploaded_hist": {},
        "demo_mode": False,
        "last_update": "",
        "tz": 3,
        "day_offset": 0,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def render_live_card(lg_name, m, ppg_mode, sigs):
    _, mt = match_minute(m)
    hs = m.get("hs") if m.get("hs") is not None else "-"
    as_ = m.get("as") if m.get("as") is not None else "-"
    bh = ppg_badge_html(m, "h", ppg_mode)
    ba = ppg_badge_html(m, "a", ppg_mode)
    pos_h = f"#{(m.get('tpos') or {}).get('h')} " if (m.get("tpos") or {}).get("h") else ""
    pos_a = f"#{(m.get('tpos') or {}).get('a')} " if (m.get("tpos") or {}).get("a") else ""

    # Özet istatistik çipleri
    chips = []
    for key, label in (
        ("shots", "Şut"),
        ("sot", "İsab."),
        ("corn", "Korner"),
        ("da", "T.Atak"),
        ("poss", "Top"),
        ("xg", "xG"),
        ("rc", "🟥"),
    ):
        v = stat_get(m.get("stats"), key)
        if v:
            if key == "rc" and v[0] == "0" and v[1] == "0":
                continue
            chips.append(f'<span class="stat-chip">{label}: <b>{v[0]}-{v[1]}</b></span>')

    # 1X2 oran özeti
    o1x2 = (m.get("odds") or {}).get("1X2")
    if o1x2 and len(o1x2) >= 3:
        parts = []
        for lbl, pair in zip(("1", "X", "2"), o1x2):
            o, c = pair
            cls = "odds-up" if c > o else ("odds-down" if c < o else "")
            arr = "↑" if c > o else ("↓" if c < o else "")
            parts.append(f'{lbl}: <span class="{cls}">{arr}{c:.2f}</span>')
        chips.append(f'<span class="stat-chip">{" · ".join(parts)}</span>')

    sig_html = ""
    for e in sigs:
        sig_html += (
            f'<div class="sig-box">{sig_stars(e["strength"])} {e["pick"]} '
            f'<span style="float:right; color:#fff;">%{e["strength"]} · {e["name"]}</span></div>'
        )

    card_cls = "match-card match-card-sig" if sigs else "match-card"
    st.markdown(
        f"""
        <div class="{card_cls}">
            <div class="league-tag">{lg_name} &nbsp; <span class="live-dot">● {mt}</span></div>
            <div class="team-row">
                <span>{pos_h}{m['home']}{bh}</span>
                <span class="score-pill">{hs} - {as_}</span>
            </div>
            <div class="team-row">
                <span>{pos_a}{m['away']}{ba}</span>
                <span style="font-size:0.78rem; color:#94a3b8;">{fmt_time(m['ts'], st.session_state['tz'])}</span>
            </div>
            <div class="stat-strip">{''.join(chips) if chips else '<span style="color:#64748b;">Canlı istatistik bekleniyor...</span>'}</div>
            {sig_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def main():
    st.set_page_config(
        page_title="Progruzy Mobil • 11 Canlı Strateji & PPG",
        page_icon="⚽",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    init_state()
    inject_css()

    st.markdown("### ⚽ Progruzy Mobil — Canlı Sinyal, PPG & Oran Analizi")

    # ---------- KENAR ÇUBUĞU (AYARLAR)
    with st.sidebar:
        st.header("⚙️ Genel Ayarlar")
        tz_val = st.selectbox("Saat Dilimi", list(range(-12, 15)), index=15, format_func=lambda h: f"GMT{h:+d}")
        st.session_state["tz"] = tz_val
        st.session_state["cfg"]["timezone"] = tz_val

        ppg_choice = st.radio(
            "PPG Form Modu",
            ["İç Saha / Deplasman", "Genel (Toplam)", "Kapalı"],
            index=0,
        )
        ppg_mode = {"İç Saha / Deplasman": "ven", "Genel (Toplam)": "all", "Kapalı": "off"}[ppg_choice]

        st.divider()
        st.subheader("🎯 Strateji Filtresi (11 Sistem)")
        min_str_label = st.selectbox(
            "Minimum Güven Seviyesi",
            ["Tümü (%65+ ★)", "Güçlü (%75+ ★★)", "Çok Güçlü (%85+ ★★★)"],
            index=0,
        )
        min_strength = {"Tümü (%65+ ★)": 65, "Güçlü (%75+ ★★)": 75, "Çok Güçlü (%85+ ★★★)": 85}[min_str_label]

        disabled_codes = []
        with st.expander("Stratejileri Aç / Kapat", expanded=False):
            for code, title in STRATEGY_META:
                if not st.checkbox(title, value=True, key=f"en_{code}"):
                    disabled_codes.append(code)

    # ---------- ÜST HIZLI EYLEM ÇUBUĞU
    c1, c2, c3 = st.columns([2, 2, 1.2])
    with c1:
        btn_live = st.button("🔴 Canlı Maçları & 11 Stratejiyi Tara", type="primary", use_container_width=True)
    with c2:
        btn_day = st.button("📅 Günün Bültenini & PPG'yi Yükle", use_container_width=True)
    with c3:
        btn_demo = st.button("🧪 Demo Test", use_container_width=True)

    if btn_demo:
        lg_demo, tbl_demo = make_demo_data()
        st.session_state["live_leagues"] = [
            {"name": lg["name"], "ids": lg["ids"], "matches": [m for m in lg["matches"] if m["status"] == "2"]}
            for lg in lg_demo
            if any(m["status"] == "2" for m in lg["matches"])
        ]
        st.session_state["day_leagues"] = lg_demo
        st.session_state["tables_cache"] = tbl_demo
        st.session_state["demo_mode"] = True
        st.session_state["last_update"] = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).strftime("%H:%M:%S")
        new_n = sync_signal_log(lg_demo, st.session_state["sig_log"], min_strength, disabled_codes)
        st.success(f"Demo verileri yüklendi! {new_n} aktif sinyal günlüğe işlendi.")

    if btn_live:
        pbar = st.progress(0.0, text="Canlı futbol maçları aranıyor...")
        try:
            def _cb(txt, frac):
                pbar.progress(min(max(frac, 0.0), 1.0), text=txt)

            live_lgs, tcache = load_live_only(st.session_state["cfg"], st.session_state["tz"], _cb)
            st.session_state["live_leagues"] = live_lgs
            st.session_state["tables_cache"].update(tcache)
            st.session_state["demo_mode"] = False
            st.session_state["last_update"] = (
                dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=st.session_state["tz"])
            ).strftime("%H:%M:%S")
            new_n = sync_signal_log(live_lgs, st.session_state["sig_log"], min_strength, disabled_codes)
            pbar.empty()
            tot_live = sum(len(lg["matches"]) for lg in live_lgs)
            st.success(f"{tot_live} canlı maç tarandı. Yeni sinyal: {new_n}")
        except Exception as e:
            pbar.empty()
            st.error(f"Canlı veri çekilemedi: {e}")

    # Gün seçiciyi kompakt biçimde sunalım
    today = today_in_tz(st.session_state["tz"])
    day_options = list(range(-7, 8))

    def fmt_day(off):
        d = today + dt.timedelta(days=off)
        return f"Bugün ({d.strftime('%d.%m')})" if off == 0 else f"{WEEKDAYS_TR[d.weekday()]} ({d.strftime('%d.%m')})"

    if btn_day:
        pbar = st.progress(0.0, text="Günün futbol maçları yükleniyor...")
        try:
            def _cb2(txt, frac):
                pbar.progress(min(max(frac, 0.0), 1.0), text=txt)

            day_lgs, tcache = load_full_day(
                st.session_state["cfg"], st.session_state["day_offset"], st.session_state["tz"], True, _cb2
            )
            st.session_state["day_leagues"] = day_lgs
            if st.session_state["day_offset"] == 0:
                st.session_state["live_leagues"] = [
                    {"name": lg["name"], "ids": lg["ids"], "matches": [m for m in lg["matches"] if m["status"] == "2"]}
                    for lg in day_lgs
                    if any(m["status"] == "2" for m in lg["matches"])
                ]
            st.session_state["tables_cache"].update(tcache)
            st.session_state["demo_mode"] = False
            st.session_state["last_update"] = (
                dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=st.session_state["tz"])
            ).strftime("%H:%M:%S")
            sync_signal_log(day_lgs, st.session_state["sig_log"], min_strength, disabled_codes)
            pbar.empty()
            tot_m = sum(len(lg["matches"]) for lg in day_lgs)
            st.success(f"Seçili gün için {tot_m} futbol maçı yüklendi.")
        except Exception as e:
            pbar.empty()
            st.error(f"Bülten yüklenemedi: {e}")

    if st.session_state["last_update"]:
        mode_lbl = "DEMO" if st.session_state["demo_mode"] else "CANLI VERİ"
        st.caption(f"Durum: {mode_lbl} · Son Güncelleme: {st.session_state['last_update']} · Saat: GMT{st.session_state['tz']:+d}")

    # ---------- SEKMELER
    tab_live, tab_odds, tab_detail, tab_log = st.tabs(
        ["🔴 Canlı & 11 Strateji", "📉 Oran Hareketleri & PPG", "🔍 Maç Detayı", "📥 Sinyal Günlüğü & CSV"]
    )

    # ========================================================== SEKME 1: CANLI & 11 STRATEJİ
    with tab_live:
        live_lgs = st.session_state["live_leagues"]
        f1, f2, f3 = st.columns([1.4, 1.4, 1.2])
        with f1:
            only_sig = st.toggle("Sadece Sinyalli Maçları Göster", value=False)
        with f2:
            star_choice = st.selectbox(
                "Yıldız Filtresi",
                ["Tümü (%65+ ★)", "★★ ve ★★★ (%75+)", "Sadece ★★★ (%85+)"],
                index=0,
                label_visibility="collapsed",
            )
            eff_min = {"Tümü (%65+ ★)": 65, "★★ ve ★★★ (%75+)": 75, "Sadece ★★★ (%85+)": 85}[star_choice]
            eff_min = max(eff_min, min_strength)
        with f3:
            if st.session_state["sig_log"]:
                st.download_button(
                    "📥 Sinyalleri CSV İndir",
                    data=build_signals_csv(st.session_state["sig_log"]),
                    file_name=f"progruzy_sinyaller_{today.isoformat()}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

        if not live_lgs:
            st.info("Henüz canlı maç taranmadı. Yukarıdan **Canlı Maçları & 11 Stratejiyi Tara** veya **Demo Test** butonuna dokunun.")
        else:
            shown = 0
            sig_total = 0
            # Önce sinyalli maçları en üste sırala
            cards = []
            for lg in live_lgs:
                for m in lg["matches"]:
                    sigs = active_signals(m, min_strength=eff_min, disabled_codes=disabled_codes)
                    if sigs:
                        sig_total += len(sigs)
                    if only_sig and not sigs:
                        continue
                    max_s = sigs[0]["strength"] if sigs else 0
                    cards.append((max_s, lg["name"], m, sigs))

            cards.sort(key=lambda x: -x[0])
            st.caption(f"Toplam Canlı Maç: {sum(len(lg['matches']) for lg in live_lgs)} · Aktif Sinyal: {sig_total}")
            for _, lg_name, m, sigs in cards:
                render_live_card(lg_name, m, ppg_mode, sigs)
                shown += 1
            if shown == 0:
                st.warning("Seçilen filtreye uygun sinyalli canlı maç şu an yok.")

    # ========================================================== SEKME 2: ORAN HAREKETLERİ & PPG
    with tab_odds:
        dc1, dc2 = st.columns([2, 1.5])
        with dc1:
            sel_day = st.selectbox(
                "Gün Seçin (Bülten yüklemek için seçip yukarıdan 'Günün Bültenini Yükle'ye basın)",
                day_options,
                index=day_options.index(st.session_state["day_offset"]),
                format_func=fmt_day,
            )
            st.session_state["day_offset"] = sel_day
        with dc2:
            mk_label = st.selectbox("Market Filtresi", list(MARKET_FILTERS.keys()), index=0)

        with st.expander("🎚️ Yükseliş / Düşüş ve Oran Filtreleri", expanded=True):
            fc1, fc2 = st.columns(2)
            with fc1:
                st.markdown("**📈 Yükseliş (Vzlöt)**")
                r_a = st.text_input("Açılış ≤ (örn: 1.35)", value="", key="rA")
                r_b = st.text_input("Anlık ≥ (örn: 1.80)", value="", key="rB")
            with fc2:
                st.markdown("**📉 Düşüş (Padenie)**")
                f_c = st.text_input("Açılış ≥ (örn: 2.20)", value="2.20", key="fC")
                f_d = st.text_input("Anlık ≤ (örn: 1.75)", value="1.75", key="fD")

            fc3, fc4 = st.columns(2)
            with fc3:
                min_cur = st.number_input("Minimum Anlık Oran (1.30 altı eleme)", min_value=1.00, max_value=10.00, value=1.31, step=0.05)
            with fc4:
                show_all_matches = st.toggle("Filtresiz Tüm Maçları ve PPG'yi Listele", value=False)

        day_lgs = st.session_state["day_leagues"]
        if not day_lgs:
            st.info("Günün bülteni yüklü değil. Yukarıdan **Günün Bültenini & PPG'yi Yükle** veya **Demo Test** butonuna dokunun.")
        elif show_all_matches:
            all_rows = []
            for lg in day_lgs:
                for m in lg["matches"]:
                    o1x2 = (m.get("odds") or {}).get("1X2")
                    tot = (m.get("odds") or {}).get("TOTAL") or {}
                    t25 = tot.get("2.5") or (tot[default_line(tot)] if tot else None)
                    btts = (m.get("odds") or {}).get("BTTS")
                    all_rows.append(
                        {
                            "Saat": fmt_time(m["ts"], st.session_state["tz"]),
                            "Lig": lg["name"],
                            "Ev Sahibi": m["home"],
                            "Ev PPG": ppg_text(m, "h", ppg_mode if ppg_mode != "off" else "ven"),
                            "Deplasman": m["away"],
                            "Dep PPG": ppg_text(m, "a", ppg_mode if ppg_mode != "off" else "ven"),
                            "MS 1": f"{o1x2[0][0]:.2f}→{o1x2[0][1]:.2f}" if o1x2 else "-",
                            "MS X": f"{o1x2[1][0]:.2f}→{o1x2[1][1]:.2f}" if o1x2 else "-",
                            "MS 2": f"{o1x2[2][0]:.2f}→{o1x2[2][1]:.2f}" if o1x2 else "-",
                            "2.5 Üst": f"{t25[0][0]:.2f}→{t25[0][1]:.2f}" if t25 else "-",
                            "KG Var": f"{btts[0][0]:.2f}→{btts[0][1]:.2f}" if btts else "-",
                            "Skor": result_text(m),
                        }
                    )
            st.dataframe(all_rows, use_container_width=True, hide_index=True)
        else:
            rA, rB, fC, fD = num(r_a), num(r_b), num(f_c), num(f_d)
            rise = (rA, rB) if (rA is not None or rB is not None) else None
            fall = (fC, fD) if (fC is not None or fD is not None) else None
            if not rise and not fall:
                st.warning("En az bir yükseliş veya düşüş kriteri girin.")
            else:
                rows = filter_odds_rows(
                    day_lgs,
                    rise=rise,
                    fall=fall,
                    markets=MARKET_FILTERS[mk_label],
                    tz=st.session_state["tz"],
                    min_cur_odds=min_cur,
                )
                ev = [r for r in rows if r["won"] is not None]
                wins = sum(1 for r in ev if r["won"])
                roi = (sum((r["Anlık"] - 1) if r["won"] else -1 for r in ev) / len(ev) * 100) if ev else None

                m1, m2, m3 = st.columns(3)
                m1.metric("Eşleşen Oran", len(rows))
                m2.metric("Biten / Tutan", f"{wins}/{len(ev)}" if ev else "0/0")
                m3.metric("ROI (Anlık)", f"{roi:+.1f}%" if roi is not None else "—")

                if rows:
                    st.download_button(
                        "📥 Filtrelenen Oranları CSV İndir",
                        data=build_odds_csv(rows),
                        file_name=f"progruzy_oranlar_{today.isoformat()}.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )
                    disp = [{k: v for k, v in r.items() if k not in ("id", "won")} for r in rows]
                    st.dataframe(disp, use_container_width=True, hide_index=True)
                else:
                    st.info("Bu filtrelere uyan oran hareketi bulunamadı.")

    # ========================================================== SEKME 3: MAÇ DETAYI
    with tab_detail:
        # Mevcut tüm maçları birleştir
        match_map = {}
        for src in (st.session_state["live_leagues"], st.session_state["day_leagues"]):
            for lg in src:
                for m in lg["matches"]:
                    if m["id"] not in match_map:
                        match_map[m["id"]] = (lg, m)

        if not match_map:
            st.info("Detay görmek için önce canlı maçları veya günün bültenini yükleyin.")
        else:
            ids = list(match_map.keys())

            def fmt_choice(mid):
                lg, m = match_map[mid]
                tag = "🔴 " if m["status"] == "2" else ("✅ " if m["status"] == "3" else "🕒 ")
                sc = f" [{m.get('hs')}:{m.get('as')}]" if m["status"] != "1" and m.get("hs") is not None else ""
                return f"{tag}{m['home']} - {m['away']}{sc} ({lg['name']})"

            sel_id = st.selectbox("Maç Seçin", ids, format_func=fmt_choice)
            lg_sel, m_sel = match_map[sel_id]

            # Eksik detayları isteğe bağlı çekme butonu
            if not st.session_state["demo_mode"]:
                if st.button("🔄 Bu Maçın Tablo, İstatistik ve H2H Verisini Yenile", use_container_width=True):
                    with st.spinner("Maç detayları çekiliyor..."):
                        try:
                            if m_sel["status"] != "1":
                                per = fetch_stats(st.session_state["cfg"], m_sel["id"])
                                if per:
                                    m_sel["periods"] = per
                                    m_sel["stats"] = per[0][1]
                            h2h = fetch_h2h(st.session_state["cfg"], m_sel["id"])
                            if h2h:
                                m_sel["h2h"] = h2h
                                last = extract_last(m_sel["home"], m_sel["away"], h2h)
                                if last:
                                    m_sel["last"] = last
                            if lg_sel["name"] not in st.session_state["tables_cache"]:
                                t = fetch_league_tables(st.session_state["cfg"], lg_sel)
                                if t:
                                    attach_form(lg_sel, t)
                                    st.session_state["tables_cache"][lg_sel["name"]] = t
                            st.success("Detaylar güncellendi.")
                        except Exception as e:
                            st.error(f"Detay çekilemedi: {e}")

            dt1, dt2, dt3, dt4 = st.tabs(["🚨 11 Strateji Dökümü", "📊 İstatistikler (xG)", "🏆 Puan Tablosu", "⚔️ Form & H2H + Oran"])

            with dt1:
                evs = evaluate_signals(m_sel)
                if not evs:
                    st.info("11 strateji yalnızca canlı oynanan ve istatistiği bulunan futbol maçları için hesaplanır.")
                else:
                    evs.sort(key=lambda e: (not e["triggered"], -e["strength"]))
                    for e in evs:
                        badge = f"✅ SİNYAL {sig_stars(e['strength'])} (%{e['strength']})" if e["triggered"] else f"⚪ %{e['strength']}"
                        with st.expander(f"{badge} — {e['name']} → {e['pick']}", expanded=e["triggered"]):
                            g_ok, g_t = e["gate"]
                            st.markdown(f"{'🟢' if g_ok else '🔴'} **Kapı Şartı:** {g_t}")
                            for ok, txt in e["checks"]:
                                icon = "✅" if ok is True else ("❌" if ok is False else "❔")
                                st.markdown(f"- {icon} {txt}")

            with dt2:
                per = m_sel.get("periods") or ([("Maç", m_sel["stats"])] if m_sel.get("stats") else [])
                if not per:
                    st.info("Bu maç için istatistik verisi henüz yok.")
                else:
                    pnames = [p[0] for p in per]
                    chosen_p = st.selectbox("Periyot", pnames, index=0)
                    st_rows = [
                        {m_sel["home"]: hv, "İstatistik": n, m_sel["away"]: av}
                        for n, hv, av in dict(per)[chosen_p]
                    ]
                    st.dataframe(st_rows, use_container_width=True, hide_index=True)

            with dt3:
                tabs_data = st.session_state["tables_cache"].get(lg_sel["name"])
                if not tabs_data:
                    st.info("Bu ligin puan tablosu henüz yüklenmedi.")
                else:
                    sc_tr = st.radio("Tablo Türü", ["Genel", "İç Saha", "Deplasman"], horizontal=True)
                    sc_key = {"Genel": "overall", "İç Saha": "home", "Deplasman": "away"}[sc_tr]
                    trows = sorted((tabs_data.get(sc_key) or {}).values(), key=lambda r: r.get("pos", 99))
                    nh, na = norm_team(m_sel["home"]), norm_team(m_sel["away"])
                    disp_t = []
                    for r in trows:
                        nn = norm_team(r["name"])
                        mark = "⭐ " if (nn == nh or nn == na) else ""
                        disp_t.append(
                            {
                                "#": r.get("pos"),
                                "Takım": mark + r["name"],
                                "O": r["mp"],
                                "G": r.get("w"),
                                "B": r.get("d"),
                                "M": r.get("l"),
                                "Gol": f"{r['gf']}:{r['ga']}" if r.get("gf") is not None else "",
                                "P": r["pts"],
                                "PPG": round(r["pts"] / r["mp"], 2) if r["mp"] else 0.0,
                            }
                        )
                    st.dataframe(disp_t, use_container_width=True, hide_index=True)

            with dt4:
                st.markdown("**Oran Değişimleri**")
                o_rows = []
                for mk, ln, i, (o, c) in iter_cells(m_sel.get("odds")):
                    o_rows.append(
                        {
                            "Market": MARKET_NAME.get(mk, mk),
                            "Barem": ln or "",
                            "Seçim": OUTCOME_NAME.get(mk, ["?", "?", "?"])[i],
                            "Açılış": round(o, 2),
                            "Anlık": round(c, 2),
                            "Fark": round(c - o, 2),
                        }
                    )
                if o_rows:
                    st.dataframe(o_rows, use_container_width=True, hide_index=True)
                else:
                    st.caption("Oran verisi bulunamadı.")

                st.markdown("**Son Maçlar ve H2H**")
                h2h = m_sel.get("h2h") or []
                if not h2h:
                    st.caption("H2H verisi henüz yüklenmedi.")
                else:
                    for g in h2h:
                        st.markdown(f"*{g['title']}*")
                        focus = next(
                            (t for t in (m_sel["home"], m_sel["away"]) if norm_team(t) and norm_team(t) in norm_team(g["title"])),
                            m_sel["home"],
                        )
                        badges = []
                        g_rows = []
                        for r in g["rows"][:8]:
                            rr = row_result_tr(r, focus)
                            if rr:
                                cls = {"G": "res-g", "B": "res-b", "M": "res-m"}[rr]
                                badges.append(f'<span class="{cls}">{rr}</span>')
                            d_str = (
                                (dt.datetime.fromtimestamp(r["ts"], dt.timezone.utc) + dt.timedelta(hours=st.session_state["tz"])).strftime("%d.%m.%y")
                                if r.get("ts")
                                else ""
                            )
                            g_rows.append(
                                {
                                    "Tarih": d_str,
                                    "Ev": r.get("home", ""),
                                    "Skor": r.get("score", "-"),
                                    "Dep": r.get("away", ""),
                                    "Sonuç": rr or "",
                                }
                            )
                        if badges:
                            st.markdown("".join(badges), unsafe_allow_html=True)
                        st.dataframe(g_rows, use_container_width=True, hide_index=True)

    # ========================================================== SEKME 4: SİNYAL GÜNLÜĞÜ & CSV
    with tab_log:
        sig_log = st.session_state["sig_log"]
        lc1, lc2 = st.columns(2)
        with lc1:
            st.download_button(
                "📥 Sinyal Günlüğünü CSV İndir (Excel Uyumlu)",
                data=build_signals_csv(sig_log),
                file_name=f"progruzy_sinyaller_{today.isoformat()}.csv",
                mime="text/csv",
                type="primary",
                use_container_width=True,
                disabled=not bool(sig_log),
            )
        with lc2:
            if st.button("🔄 Biten Maçları Kontrol Et & Sonuçlandır", use_container_width=True):
                if not st.session_state["demo_mode"]:
                    try:
                        fresh = parse_list_feed(fetch_feed(st.session_state["cfg"], 0, st.session_state["tz"]))
                        sync_signal_log(fresh, sig_log, min_strength, disabled_codes)
                        st.success("Sinyal sonuçları güncel skorlarla kontrol edildi.")
                    except Exception as e:
                        st.error(f"Skor güncellemesi başarısız: {e}")
                else:
                    st.info("Demo modunda sonuçlar sabittir.")

        # Geçmiş CSV yükleme (Streamlit Cloud uyku sıfırlamasına karşı)
        up = st.file_uploader("📂 Eski Sinyal CSV Dosyanı Yükle (Geçmiş Başarı Oranlarını Birleştir)", type=["csv"])
        if up is not None:
            st.session_state["uploaded_hist"] = parse_uploaded_signals_csv(up.getvalue())
            st.success("Eski sinyal arşivi istatistiklere eklendi.")

        # Strateji bazlı başarı tablosu
        stats_agg = {k: list(v) for k, v in st.session_state["uploaded_hist"].items()}
        for r in sig_log.values():
            if r["res"] in (True, False):
                h = stats_agg.setdefault(r["name"], [0, 0])
                h[0] += 1
                h[1] += 1 if r["res"] else 0

        if stats_agg:
            st.markdown("#### 📈 Strateji Bazlı Başarı Oranları")
            s_rows = []
            for nm, (tot, won) in sorted(stats_agg.items(), key=lambda kv: -kv[1][0]):
                s_rows.append(
                    {
                        "Strateji": nm,
                        "Tamamlanan": tot,
                        "Tutan": won,
                        "Yatan": tot - won,
                        "Başarı %": f"%{round(100.0 * won / tot) if tot else 0}",
                    }
                )
            st.dataframe(s_rows, use_container_width=True, hide_index=True)

        st.markdown("#### 📋 Bu Oturumdaki Canlı Sinyaller")
        if not sig_log:
            st.info("Henüz kayıtlı canlı sinyal yok. Canlı tarama yaptığınızda tetiklenen tüm sinyaller burada birikir ve CSV olarak indirilebilir.")
        else:
            log_rows = []
            for r in reversed(list(sig_log.values())):
                log_rows.append(
                    {
                        "Saat": r["t"],
                        "Lig": r["league"],
                        "Maç": f"{r['home']} - {r['away']}",
                        "Dk / Skor": f"{r['minute']} ({r['score']})",
                        "Sinyal": r["pick"],
                        "Güven": f"{sig_stars(r['strength'])} %{r['strength']}",
                        "Final": r.get("final_score") or "—",
                        "Durum": {True: "✅ Tuttu", False: "❌ Yattı", None: "⏳ Devam", "na": "—"}.get(r["res"], "⏳"),
                        "Strateji": r["name"],
                    }
                )
            st.dataframe(log_rows, use_container_width=True, hide_index=True)


if __name__ == "__main__":
    main()

