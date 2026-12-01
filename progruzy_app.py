#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PROGRUZ TARAYICI — Flashscore / Soccerstand Oran Hareketi, Türkiye İddaa Tahmin & ROI Analizi
Streamlit Cloud ve mobil tarayıcı uyumlu tek dosyalık Türkçe sürüm (v4).
"""
import csv
import datetime as dt
import html
import io
import json
import math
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
        if mk == "1X2":
            return ["MS 1", "MS 0", "MS 2"][idx]
        if mk == "12":
            return ["MS 1", "MS 2"][idx]
        return base
    if mk in ("HC", "HCS"):
        L = num(ln)
        prefix = "Set H" if mk == "HCS" else "H"
        if L is not None:
            side_l = fmt_signed(L if idx == 0 else -L)
            return f"{prefix}{base} ({side_l})"
        return f"{prefix}{base} ({ln})"
    return f"{base} {ln}"


def to_iddaa_pick(sport_key, mk, ln, idx):
    """Asya/uluslararası bahis tercihini Türkiye İddaa karşılığına çevirir -> (tahmin, açıklama)."""
    if mk == "1X2":
        return [
            ("MS 1", "Ev sahibi kazanır"),
            ("MS 0", "Maç berabere biter"),
            ("MS 2", "Deplasman kazanır"),
        ][idx]

    if mk == "12":
        if sport_key in OT_SPORTS:
            return (f"MS {idx + 1} (Uzatma Dahil)", "Ev sahibi kazanır" if idx == 0 else "Deplasman kazanır")
        return (f"MS {idx + 1}", "Ev sahibi kazanır" if idx == 0 else "Deplasman kazanır")

    if mk == "BTTS":
        return ("KG Var", "İki takım da gol atar") if idx == 0 else ("KG Yok", "En az bir takım gol atamaz")

    L = num(ln)
    if L is None:
        return (format_outcome_label(mk, ln, idx), "")

    # Alt / Üst
    if mk == "TOTAL":
        unit = "gol" if sport_key == "football" else ("sayı" if sport_key in ("basketball", "volleyball", "handball") else "oyun")
        frac = L - math.floor(L)
        if abs(frac - 0.5) < 1e-6:
            if idx == 0:
                return (f"{L:g} Üst", f"Toplam en az {int(math.ceil(L))} {unit}")
            return (f"{L:g} Alt", f"Toplam en fazla {int(math.floor(L))} {unit}")

        if sport_key == "football":
            if abs(frac) < 1e-6:  # Tam sayı barem (2, 3, 4)
                n_int = int(round(L))
                if idx == 0:
                    safe = max(0.5, n_int - 0.5)
                    return (f"{safe:g} Üst (veya {n_int + 0.5:g} Üst)", f"Asya Üst {n_int} (tam {n_int} golde iade)")
                risky = max(0.5, n_int - 0.5)
                return (f"{n_int + 0.5:g} Alt (veya {risky:g} Alt)", f"Asya Alt {n_int} (tam {n_int} golde iade)")
            if frac < 0.5:  # .25 barem
                base_n = math.floor(L)
                if idx == 0:
                    return (f"{base_n + 0.5:g} Üst", f"Asya Üst {L:g} (güvenli: {max(0.5, base_n - 0.5):g} Üst)")
                return (f"{base_n + 0.5:g} Alt", f"Asya Alt {L:g} (en yakın İddaa baremi)")
            # .75 barem
            base_n = math.floor(L)
            if idx == 0:
                return (f"{base_n + 0.5:g} Üst", f"Asya Üst {L:g} (en yakın İddaa baremi)")
            return (f"{base_n + 0.5:g} Alt (veya {base_n + 1.5:g} Alt)", f"Asya Alt {L:g}")

        return (f"{L:g} Üst" if idx == 0 else f"{L:g} Alt", "")

    # Handikaplar
    side_l = L if idx == 0 else -L
    s = "1" if idx == 0 else "2"

    if mk == "HCS":
        return (f"Set Handikap {s} ({fmt_signed(side_l)})", "Set farkı handikabı")

    if sport_key != "football":
        return (f"Handikaplı MS {s} ({fmt_signed(side_l)})", "İddaa 2 ihtimalli handikap")

    # Futbol Asya Handikap -> Türkiye İddaa (HMS / ÇŞ / B.İade)
    dc = "1-0" if idx == 0 else "0-2"
    team_lbl = "Ev" if idx == 0 else "Dep"

    def hms_pos_half(k_half):
        k = int(round(k_half + 0.5))
        if k <= 1:
            return f"Çifte Şans {dc}"
        return f"HMS {k}:0 → 1" if idx == 0 else f"HMS 0:{k} → 2"

    def hms_neg_half(k_half):
        k = int(round(abs(k_half) - 0.5))
        if k <= 0:
            return f"MS {s}"
        return f"HMS 0:{k} → 1" if idx == 0 else f"HMS {k}:0 → 2"

    if abs(side_l) < 1e-6:
        return (
            f"Beraberlikte İade {s}",
            f"{team_lbl} kazanır, beraberlikte iade (alternatif: Çifte Şans {dc})",
        )

    if side_l > 0:
        if abs((side_l - 0.5) - round(side_l - 0.5)) < 1e-6:
            k = int(round(side_l + 0.5))
            if k == 1:
                return (f"Çifte Şans {dc}", f"{team_lbl} yenilmezse kazanır (veya HMS {'1:0 → 1' if idx == 0 else '0:1 → 2'})")
            return (hms_pos_half(side_l), f"{team_lbl} en fazla {k - 1} farkla yenilse bile kazanır")

        if abs(side_l - 0.25) < 1e-6:
            return (f"Çifte Şans {dc}", f"Güvenli karşılık · yüksek oran: Beraberlikte İade {s}")

        safe_half = math.floor(side_l + 0.5) + 0.5
        alt_half = safe_half - 1.0
        alt_str = hms_pos_half(alt_half) if alt_half >= 0.5 else f"Beraberlikte İade {s}"
        k_safe = int(round(safe_half + 0.5))
        return (
            hms_pos_half(safe_half),
            f"{team_lbl} {k_safe - 1} farkla yenilse bile kazanır (yüksek oran: {alt_str})",
        )

    # side_l < 0
    a = abs(side_l)
    if abs((a - 0.5) - round(a - 0.5)) < 1e-6:
        k = int(round(a - 0.5))
        if k == 0:
            return (f"MS {s}", f"{team_lbl} doğrudan kazanır")
        return (hms_neg_half(side_l), f"{team_lbl} en az {k + 1} farkla kazanmalı")

    if abs(a - 0.25) < 1e-6:
        return (f"Beraberlikte İade {s}", f"Güvenli karşılık · yüksek oran: MS {s}")

    safe_neg = -(math.ceil(a - 0.5) - 0.5)
    risky_neg = safe_neg - 1.0
    return (
        hms_neg_half(safe_neg),
        f"Güvenli İddaa karşılığı (yüksek oran: {hms_neg_half(risky_neg)})",
    )


def prob_shift(o, c):
    """Örtük olasılık değişimi (% puan): pozitif = oran düşüşü (olasılık artışı)."""
    if not o or not c or o <= 1.0 or c <= 1.0:
        return 0.0
    return (1.0 / c - 1.0 / o) * 100.0


def calc_confidence_score(dp, rel_pct, consensus, opp_rise, cur_odds):
    """Saturasyon kontrollü 0–98 güven skoru (99 yığılmasını önler)."""
    dp_pts = 48.0 * (dp / (dp + 12.0))
    rel_pts = 10.0 * (max(0.0, rel_pct) / (max(0.0, rel_pct) + 25.0))
    score = 20.0 + dp_pts + rel_pts
    if consensus:
        score += 16.0
    if opp_rise:
        score += 5.0
    if 1.55 <= cur_odds <= 2.40:
        score += 3.0
    return int(round(max(1.0, min(98.0, score))))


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

    if identified_any:
        out_same = {ln: pair for ln, pair in groups_same.items() if pair[0] and pair[1]}
        if out_same:
            return out_same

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
                iddaa_pick, _ = to_iddaa_pick(sport_key, mk, ln, i)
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
                        "iddaa": iddaa_pick,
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


# ========================================================== OTOMATİK TAHMİN MOTORU
def generate_auto_predictions(
    sport_key,
    leagues,
    tz=3,
    min_odds=1.45,
    max_odds=3.50,
    min_dp=4.0,
    min_score=55,
    only_consensus=False,
    include_traps=True,
    status_mode="all",
    one_per_match=True,
):
    preds = []

    for lg in leagues:
        for m in lg["matches"]:
            if status_mode == "upcoming" and m["status"] != "1":
                continue
            if status_mode == "finished" and m["status"] != "3":
                continue
            odds = m.get("odds") or {}
            if not odds:
                continue

            hc_key = "HCS" if (sport_key in ("tennis", "volleyball") and "HCS" in odds) else "HC"
            hc_lines = odds.get(hc_key) or {}
            hc_main_ln = default_line(hc_lines) if hc_lines else None
            hc_home_drop = bool(hc_main_ln and hc_lines[hc_main_ln][0][1] < hc_lines[hc_main_ln][0][0])
            hc_away_drop = bool(hc_main_ln and hc_lines[hc_main_ln][1][1] < hc_lines[hc_main_ln][1][0])

            tot_lines = odds.get("TOTAL") or {}
            tot_main_ln = default_line(tot_lines) if tot_lines else None
            tot_over_drop = bool(tot_main_ln and tot_lines[tot_main_ln][0][1] < tot_lines[tot_main_ln][0][0])
            tot_under_drop = bool(tot_main_ln and tot_lines[tot_main_ln][1][1] < tot_lines[tot_main_ln][1][0])

            btts = odds.get("BTTS")
            btts_yes_drop = bool(btts and btts[0][1] < btts[0][0])
            btts_no_drop = bool(btts and btts[1][1] < btts[1][0])

            side_mk = "1X2" if "1X2" in odds else ("12" if "12" in odds else None)
            fin = m["status"] == "3"
            cands = []

            def add_drop_cand(mk, ln, idx, o, c, consensus, opp_rise, reasons, signal_type):
                if c < min_odds or c > max_odds or c >= o:
                    return
                dp = prob_shift(o, c)
                if dp < min_dp:
                    return
                rel_drop = ((o - c) / o) * 100.0
                score_int = calc_confidence_score(dp, rel_drop, consensus, opp_rise, c)
                if only_consensus and not consensus:
                    return
                if score_int < min_score:
                    return
                won = evaluate_cell(sport_key, mk, ln, idx, m["hs"], m["as"]) if fin else None
                iddaa_pick, iddaa_note = to_iddaa_pick(sport_key, mk, ln, idx)
                cands.append(
                    {
                        "id": m["id"],
                        "sport": SPORT_TITLE[sport_key],
                        "league": lg["name"],
                        "time": fmt_time(m["ts"], tz),
                        "ts": m["ts"],
                        "status": m["status"],
                        "home": m["home"],
                        "away": m["away"],
                        "match": f"{m['home']} - {m['away']}",
                        "market_key": mk,
                        "market": MARKET_NAME[mk],
                        "line": ln or "",
                        "outcome": format_outcome_label(mk, ln, idx),
                        "iddaa": iddaa_pick,
                        "iddaa_note": iddaa_note,
                        "open": o,
                        "cur": c,
                        "dp": dp,
                        "score_pts": score_int,
                        "consensus": consensus,
                        "signal": signal_type,
                        "reasons": " · ".join(reasons),
                        "match_score": result_text(m),
                        "won": won,
                    }
                )

            # 1) Taraf (1X2 / 1-2)
            if side_mk:
                away_idx = 2 if side_mk == "1X2" else 1
                for idx, is_home in ((0, True), (away_idx, False)):
                    o, c = odds[side_mk][idx]
                    opp_o, opp_c = odds[side_mk][away_idx if is_home else 0]
                    opp_rise = opp_c > opp_o
                    hc_conf = hc_home_drop if is_home else hc_away_drop
                    reasons = ["Taraf oran düşüşü"]
                    if hc_conf:
                        reasons.append("Handikap paralel düşüş")
                    if opp_rise:
                        reasons.append("Rakip yükselişte")
                    add_drop_cand(side_mk, None, idx, o, c, hc_conf, opp_rise, reasons, "Taraf Yüklenmesi")

                if side_mk == "1X2":
                    o, c = odds["1X2"][1]
                    opp_rise = (odds["1X2"][0][1] > odds["1X2"][0][0]) or (odds["1X2"][2][1] > odds["1X2"][2][0])
                    reasons = ["Beraberlik oran düşüşü"]
                    if tot_under_drop:
                        reasons.append("Alt baremi paralel düşüş")
                    add_drop_cand("1X2", None, 1, o, c, tot_under_drop, opp_rise, reasons, "Beraberlik Yüklenmesi")

            # 2) Ana Handikap (HC / HCS)
            if hc_main_ln:
                for idx in (0, 1):
                    o, c = hc_lines[hc_main_ln][idx]
                    opp_o, opp_c = hc_lines[hc_main_ln][1 - idx]
                    opp_rise = opp_c > opp_o
                    side_conf = False
                    if side_mk:
                        s_idx = 0 if idx == 0 else (2 if side_mk == "1X2" else 1)
                        side_conf = odds[side_mk][s_idx][1] < odds[side_mk][s_idx][0]
                    reasons = ["Ana handikap düşüşü"]
                    if side_conf:
                        reasons.append("1X2/1-2 paralel düşüş")
                    if opp_rise:
                        reasons.append("Karşı taraf yükselişte")
                    add_drop_cand(hc_key, hc_main_ln, idx, o, c, side_conf, opp_rise, reasons, "Handikap Yüklenmesi")

            # 3) Alt / Üst (Ana barem + Futbolda 2.5)
            check_tot_lines = []
            if tot_main_ln:
                check_tot_lines.append(tot_main_ln)
            if sport_key == "football" and "2.5" in tot_lines and "2.5" not in check_tot_lines:
                check_tot_lines.append("2.5")

            for ln in check_tot_lines:
                o_ov, c_ov = tot_lines[ln][0]
                o_un, c_un = tot_lines[ln][1]
                reasons_ov = [f"Üst {ln} düşüşü"]
                if btts_yes_drop:
                    reasons_ov.append("KG Var paralel düşüş")
                if c_un > o_un:
                    reasons_ov.append("Alt yükselişte")
                add_drop_cand("TOTAL", ln, 0, o_ov, c_ov, btts_yes_drop, c_un > o_un, reasons_ov, "Gol Yüklenmesi")

                reasons_un = [f"Alt {ln} düşüşü"]
                if btts_no_drop:
                    reasons_un.append("KG Yok paralel düşüş")
                if c_ov > o_ov:
                    reasons_un.append("Üst yükselişte")
                add_drop_cand("TOTAL", ln, 1, o_un, c_un, btts_no_drop, c_ov > o_ov, reasons_un, "Alt Yüklenmesi")

            # 4) KG Var / Yok
            if btts:
                o_y, c_y = btts[0]
                o_n, c_n = btts[1]
                reasons_y = ["KG Var düşüşü"]
                if tot_over_drop:
                    reasons_y.append("Üst baremi paralel düşüş")
                if c_n > o_n:
                    reasons_y.append("KG Yok yükselişte")
                add_drop_cand("BTTS", None, 0, o_y, c_y, tot_over_drop, c_n > o_n, reasons_y, "KG Yüklenmesi")

                reasons_n = ["KG Yok düşüşü"]
                if tot_under_drop:
                    reasons_n.append("Alt baremi paralel düşüş")
                if c_y > o_y:
                    reasons_n.append("KG Var yükselişte")
                add_drop_cand("BTTS", None, 1, o_n, c_n, tot_under_drop, c_y > o_y, reasons_n, "KG Yok Yüklenmesi")

            # 5) Tuzak Favori Karşıtı
            if include_traps and side_mk and hc_main_ln:
                away_idx = 2 if side_mk == "1X2" else 1
                for fav_side, s_idx in ((0, 0), (1, away_idx)):
                    fav_o, fav_c = odds[side_mk][s_idx]
                    if fav_o <= 1.75 and fav_c > fav_o:
                        trap_dp = -prob_shift(fav_o, fav_c)
                        if trap_dp < min_dp:
                            continue
                        dog_side = 1 - fav_side
                        dog_o, dog_c = hc_lines[hc_main_ln][dog_side]
                        if dog_c < min_odds or dog_c > max_odds:
                            continue
                        hc_fav_rise = hc_lines[hc_main_ln][fav_side][1] > hc_lines[hc_main_ln][fav_side][0]
                        dog_drop = dog_c < dog_o
                        rel_rise = ((fav_c - fav_o) / fav_o) * 100.0
                        score_int = calc_confidence_score(trap_dp, rel_rise, hc_fav_rise, dog_drop, dog_c)
                        if only_consensus and not hc_fav_rise:
                            continue
                        if score_int < min_score:
                            continue
                        reasons = [f"Tuzak favori yükselişi ({fav_o:.2f}→{fav_c:.2f})"]
                        if hc_fav_rise:
                            reasons.append("Favori handikabı da yükseliyor")
                        if dog_drop:
                            reasons.append("Rakip handikap düşüşte")
                        won = evaluate_cell(sport_key, hc_key, hc_main_ln, dog_side, m["hs"], m["as"]) if fin else None
                        iddaa_pick, iddaa_note = to_iddaa_pick(sport_key, hc_key, hc_main_ln, dog_side)
                        cands.append(
                            {
                                "id": m["id"],
                                "sport": SPORT_TITLE[sport_key],
                                "league": lg["name"],
                                "time": fmt_time(m["ts"], tz),
                                "ts": m["ts"],
                                "status": m["status"],
                                "home": m["home"],
                                "away": m["away"],
                                "match": f"{m['home']} - {m['away']}",
                                "market_key": hc_key,
                                "market": MARKET_NAME[hc_key],
                                "line": hc_main_ln,
                                "outcome": format_outcome_label(hc_key, hc_main_ln, dog_side),
                                "iddaa": iddaa_pick,
                                "iddaa_note": iddaa_note,
                                "open": dog_o,
                                "cur": dog_c,
                                "dp": trap_dp,
                                "score_pts": score_int,
                                "consensus": hc_fav_rise,
                                "signal": "Tuzak Favori Karşıtı",
                                "reasons": " · ".join(reasons),
                                "match_score": result_text(m),
                                "won": won,
                            }
                        )

            if not cands:
                continue
            cands.sort(key=lambda x: (x["score_pts"], x["consensus"], x["dp"]), reverse=True)
            if one_per_match:
                preds.append(cands[0])
            else:
                preds.extend(cands[:2])

    preds.sort(key=lambda x: (x["score_pts"], x["consensus"], x["dp"]), reverse=True)
    return preds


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
            "Asya Tercih",
            "Türkiye İddaa",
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
                r["iddaa"],
                r["dir"],
                f"{r['open']:.2f}".replace(".", ","),
                f"{r['cur']:.2f}".replace(".", ","),
                f"{r['diff']:+.2f}".replace(".", ","),
                r["score"],
                {True: "Kazandı", False: "Kaybetti", None: ""}[r["won"]],
            ]
        )
    return buf.getvalue().encode("utf-8-sig")


def build_auto_csv(preds):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(
        [
            "Güven Puanı",
            "Çift Onay",
            "Sinyal",
            "Spor",
            "Lig",
            "Saat",
            "Maç",
            "Türkiye İddaa Tahmini",
            "İddaa Açıklaması",
            "Asya Referans",
            "Açılış",
            "Güncel",
            "Olasılık Kayması (%)",
            "Gerekçe",
            "Skor",
            "Sonuç",
        ]
    )
    for p in preds:
        w.writerow(
            [
                p["score_pts"],
                "Evet" if p["consensus"] else "Hayır",
                p["signal"],
                p["sport"],
                p["league"],
                p["time"],
                p["match"],
                p["iddaa"],
                p["iddaa_note"],
                p["outcome"],
                f"{p['open']:.2f}".replace(".", ","),
                f"{p['cur']:.2f}".replace(".", ","),
                f"{p['dp']:+.1f}".replace(".", ","),
                p["reasons"],
                p["match_score"],
                {True: "Kazandı", False: "Kaybetti", None: ""}[p["won"]],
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
                            "1X2": [o(4.20, 3.80), o(3.60, 3.70), o(1.45, 1.88)],
                            "TOTAL": {
                                "1.5": [o(1.30, 1.25), o(3.60, 3.80)],
                                "2.5": [o(2.05, 2.10), o(1.85, 1.82)],
                            },
                            "HC": {"0.5": [o(2.40, 1.84), o(1.60, 2.02)]},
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
                            "1X2": [o(3.60, 3.95), o(4.06, 4.06), o(2.53, 1.91)],
                            "TOTAL": {"2.5": [o(1.95, 2.10), o(1.90, 1.82)]},
                            "HC": {"0": [o(2.25, 2.50), o(2.45, 1.75)]},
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
                            "HC": {"1.25": [o(2.50, 1.82), o(1.55, 2.05)]},
                            "BTTS": [o(1.95, 1.65), o(1.85, 2.25)],
                        },
                        "3",
                        3,
                        1,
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
                            "1X2": [o(2.80, 2.30), o(4.10, 3.90), o(1.50, 1.88)],
                            "12": [o(2.34, 2.05), o(1.60, 1.80)],
                            "TOTAL": {"4.5": [o(3.34, 1.55), o(1.30, 2.40)]},
                            "HC": {"1.5": [o(1.75, 1.60), o(2.10, 2.35)]},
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
                            "12": [o(1.45, 1.85), o(2.80, 1.95)],
                            "TOTAL": {"19.5": [o(1.90, 1.90), o(1.86, 1.86)]},
                            "HC": {"-2.5": [o(1.75, 1.95), o(2.05, 1.80)]},
                            "HCS": {"1.5": [o(1.50, 1.65), o(2.40, 2.10)]},
                        },
                        "3",
                        0,
                        2,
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
                            "12": [o(2.40, 1.75), o(1.55, 2.05)],
                            "TOTAL": {"160.5": [o(1.90, 1.90), o(1.80, 1.80)]},
                            "HCS": {"-1.5": [o(2.35, 1.95), o(1.60, 1.85)]},
                        },
                        "3",
                        3,
                        1,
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


def render_prediction_card(p):
    pts = p["score_pts"]
    tier_cls = "tier-hi" if pts >= 78 else ("tier-mid" if pts >= 65 else "tier-lo")
    cons_badge = '<span class="tag-cons">✅ Çift Onaylı</span>' if p["consensus"] else '<span class="tag-single">Tek Market</span>'
    trap_badge = '<span class="tag-trap">⚠️ Tuzak Karşıtı</span>' if "Tuzak" in p["signal"] else f'<span class="tag-sig">{html.escape(p["signal"])}</span>'
    res_badge = ""
    if p["won"] is True:
        res_badge = f'<span class="tag-win">✅ {html.escape(p["match_score"])}</span>'
    elif p["won"] is False:
        res_badge = f'<span class="tag-lose">❌ {html.escape(p["match_score"])}</span>'
    elif p["match_score"] != "-":
        res_badge = f'<span class="tag-pend">⏳ {html.escape(p["match_score"])}</span>'

    show_asian = p["iddaa"] != p["outcome"]
    asian_html = f'<span class="tag-asian">Asya: {html.escape(p["outcome"])}</span>' if show_asian else ""
    note_html = f'<div class="p-iddaa-note">📌 {html.escape(p["iddaa_note"])}</div>' if p.get("iddaa_note") else ""

    st.markdown(
        f"""
        <div class="p-card {tier_cls}">
          <div class="p-head">
            <span class="p-lg">{html.escape(p["league"])} · {html.escape(p["time"])}</span>
            <span class="p-score-badge">Güven {pts}/100</span>
          </div>
          <div class="p-match">{html.escape(p["home"])} — {html.escape(p["away"])}</div>
          <div class="p-pick-row">
            <span class="p-pick">🇹🇷 {html.escape(p["iddaa"])}</span>
            <span class="p-odds">{p["open"]:.2f} → <b>{p["cur"]:.2f}</b> <small>(ΔP +{p["dp"]:.1f}%)</small></span>
            {res_badge}
          </div>
          {note_html}
          <div class="p-tags">{cons_badge} {trap_badge} {asian_html}</div>
          <div class="p-reason">{html.escape(p["reasons"])}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ========================================================== STREAMLIT ARAYÜZÜ
def main():
    st.set_page_config(
        page_title="Progruz — İddaa Oran & Tahmin Tarayıcı",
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
        .p-card {
            background: #141f31;
            border: 1px solid #2b4066;
            border-left: 5px solid #3498db;
            border-radius: 10px;
            padding: 11px 13px;
            margin-bottom: 10px;
        }
        .p-card.tier-hi { border-left-color: #2ecc71; }
        .p-card.tier-mid { border-left-color: #f5c542; }
        .p-card.tier-lo { border-left-color: #6c82a3; }
        .p-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 8px;
            margin-bottom: 4px;
        }
        .p-lg { color: #9ab0cc; font-size: 0.78rem; font-weight: 600; }
        .p-score-badge {
            background: #0a1119;
            color: #f5c542;
            padding: 2px 8px;
            border-radius: 99px;
            font-size: 0.76rem;
            font-weight: 700;
            white-space: nowrap;
        }
        .p-match { color: #f2f6fc; font-size: 0.98rem; font-weight: 700; margin-bottom: 7px; }
        .p-pick-row {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 8px;
            margin-bottom: 5px;
        }
        .p-pick {
            background: #1b4332;
            border: 1px solid #2ecc71;
            color: #ffffff;
            padding: 4px 10px;
            border-radius: 6px;
            font-weight: 700;
            font-size: 0.88rem;
        }
        .p-odds { color: #d5e2f5; font-size: 0.86rem; }
        .p-iddaa-note { color: #c7d9f2; font-size: 0.80rem; margin-bottom: 6px; }
        .p-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 5px; }
        .tag-cons { background: #143d2b; color: #52e09b; padding: 2px 7px; border-radius: 5px; font-size: 0.74rem; font-weight: 600; }
        .tag-single { background: #223047; color: #9ab0cc; padding: 2px 7px; border-radius: 5px; font-size: 0.74rem; }
        .tag-sig { background: #1e2d47; color: #8ab4f8; padding: 2px 7px; border-radius: 5px; font-size: 0.74rem; }
        .tag-asian { background: #263147; color: #cbd6e6; padding: 2px 7px; border-radius: 5px; font-size: 0.74rem; }
        .tag-trap { background: #472b15; color: #ffb74d; padding: 2px 7px; border-radius: 5px; font-size: 0.74rem; font-weight: 600; }
        .tag-win { background: #143d2b; color: #2ecc71; padding: 2px 8px; border-radius: 5px; font-size: 0.8rem; font-weight: 700; }
        .tag-lose { background: #42181d; color: #ff6b6b; padding: 2px 8px; border-radius: 5px; font-size: 0.8rem; font-weight: 700; }
        .tag-pend { background: #223047; color: #f5c542; padding: 2px 8px; border-radius: 5px; font-size: 0.8rem; font-weight: 700; }
        .p-reason { color: #8ea2be; font-size: 0.78rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.title("📉 Progruz — İddaa Oran & Otomatik Tahmin")
    st.caption("Flashscore oran kaymalarını tarar, Türkiye İddaa (HMS / Çifte Şans / B.İade) karşılıklarını üretir ve ROI hesaplar.")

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

    # ---------- VERİ KONTROLÜ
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

    tab_auto, tab_filter, tab_all = st.tabs(
        ["🤖 İddaa Tahminleri", "🎯 Manuel Filtre & ROI", "📋 Tüm Maçlar"]
    )

    # ====================================================== SEKME 1: OTOMATİK TAHMİNLER
    with tab_auto:
        with st.expander("🎛️ Otomatik Tahmin Ayarları", expanded=True):
            a1, a2, a3, a4 = st.columns(4)
            with a1:
                min_odds = st.number_input("Min. Güncel Oran", min_value=1.10, max_value=5.00, value=1.45, step=0.05)
            with a2:
                max_odds = st.number_input("Maks. Güncel Oran", min_value=1.30, max_value=15.00, value=3.50, step=0.10)
            with a3:
                min_dp = st.slider("Min. Olasılık Kayması (ΔP %)", 1.0, 20.0, 4.0, 0.5)
            with a4:
                min_score = st.slider("Min. Güven Puanı", 30, 90, 55, 5)

            o1, o2, o3, o4 = st.columns(4)
            with o1:
                status_opt = st.selectbox(
                    "Maç Durumu",
                    [("all", "Tümü (Backtest dahil)"), ("upcoming", "Sadece Başlamamış"), ("finished", "Sadece Bitmiş")],
                    index=0,
                    format_func=lambda x: x[1],
                )[0]
            with o2:
                only_cons = st.checkbox("Sadece Çift Onaylı", value=False, help="İki ilişkili marketin aynı yönde hareket ettiği maçlar.")
            with o3:
                inc_traps = st.checkbox("Tuzak Favori Karşıtı", value=True, help="Sert yükselen favorilere karşı rakip handikap önerir.")
            with o4:
                one_per = st.checkbox("Maç başına en güçlü 1 tahmin", value=True)

        preds = generate_auto_predictions(
            sport_key,
            leagues,
            tz=tz,
            min_odds=float(min_odds),
            max_odds=float(max_odds),
            min_dp=float(min_dp),
            min_score=int(min_score),
            only_consensus=only_cons,
            include_traps=inc_traps,
            status_mode=status_opt,
            one_per_match=one_per,
        )

        if not preds:
            st.warning(
                "Bu eşiklerle eşleşen otomatik tahmin bulunamadı. "
                "**Min. Olasılık Kayması** veya **Min. Güven Puanı** değerlerini biraz düşürmeyi deneyin."
            )
        else:
            ev = [p for p in preds if p["won"] is not None]
            wins = sum(1 for p in ev if p["won"])
            win_pct = (100.0 * wins / len(ev)) if ev else None
            roi = (sum((p["cur"] - 1.0) if p["won"] else -1.0 for p in ev) / len(ev) * 100.0) if ev else None
            cons_cnt = sum(1 for p in preds if p["consensus"])

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Üretilen Tahmin", len(preds))
            m2.metric("Çift Onaylı", cons_cnt)
            m3.metric("İsabet", f"{wins}/{len(ev)} (%{win_pct:.0f})" if ev else "Bekliyor")
            m4.metric("Oto-ROI (Güncel)", f"{roi:+.1f}%" if roi is not None else "-")

            st.download_button(
                "📥 İddaa Tahminlerini CSV (Excel) Olarak İndir",
                data=build_auto_csv(preds),
                file_name=f"progruz_iddaa_{sport_key}_{day_off:+d}.csv",
                mime="text/csv",
                use_container_width=True,
            )

            view_mode = st.radio(
                "Görünüm",
                ["Kart Görünümü (Mobil)", "Özet Tablo"],
                horizontal=True,
                label_visibility="collapsed",
            )

            if view_mode == "Kart Görünümü (Mobil)":
                for p in preds:
                    render_prediction_card(p)
            else:
                tbl = []
                for p in preds:
                    res_icon = {True: "✅", False: "❌", None: "⏳"}[p["won"]]
                    tbl.append(
                        {
                            "Güven": f"{p['score_pts']}/100",
                            "Onay": "✅ Çift" if p["consensus"] else "Tek",
                            "Saat": p["time"],
                            "Maç": p["match"],
                            "İddaa Tahmini": p["iddaa"],
                            "Asya Ref.": p["outcome"],
                            "Oran": f"{p['open']:.2f} → {p['cur']:.2f}",
                            "ΔP": f"+{p['dp']:.1f}%",
                            "Skor": p["match_score"],
                            "Sonuç": res_icon,
                        }
                    )
                st.dataframe(tbl, use_container_width=True, hide_index=True)

            st.caption(
                "Not: Gösterilen oranlar uluslararası referans oranlardır; İddaa'da HMS / Çifte Şans oranlarını kupon öncesi kontrol edin. "
                "Çeyrek handikap (.25 / .75) ve iade sonuçları ROI sayımına dahil edilmez."
            )

    # ====================================================== SEKME 2: MANUEL FİLTRE & ROI
    with tab_filter:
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

        if not fcfg:
            st.info("Özel oran aralığı girdiğinizde eşleşen hareketler, İddaa karşılıkları ve ROI istatistikleri burada görünür.")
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
                        "İddaa Tahmini": r["iddaa"],
                        "Asya Ref.": r["outcome"],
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

    # ====================================================== SEKME 3: TÜM MAÇLAR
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
