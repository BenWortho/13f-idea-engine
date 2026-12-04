#!/usr/bin/env python3
"""
ETF PEER TRACKER - fetch daily prices, build total-return series, compute the
league table, and bake a self-contained index.html.

Prices: Yahoo's public chart API (no key). For every fund we take the daily
close plus the cash distributions Yahoo reports, and build our own
distributions-reinvested (total return) index:

    TR_t = TR_{t-1} * (close_t + dist_t) / close_{t-1}

so a fund's big June distribution is not counted as a loss. ETF prices are
already net of management fees, so every fund is compared after fees.

Standard library only. Run: python3 scripts/build.py
"""

import datetime as dt
import gzip
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PX = DATA / "prices"
PX.mkdir(parents=True, exist_ok=True)
# Same UA the sibling 13F site uses successfully against Yahoo from GitHub Actions.
UA = "Mozilla/5.0 etf-peer-tracker research-tool"
UA_ALT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
JUMP = 0.20          # flag any one-day total-return move bigger than this


# ---------------------------------------------------------------- fetching
LAST_ERR = {}


def get_json(url, ua=UA, attempts=3):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/json",
                                               "Accept-Encoding": "gzip"})
    for a in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                b = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    b = gzip.decompress(b)
                return json.loads(b)
        except urllib.error.HTTPError as e:
            LAST_ERR["e"] = f"HTTP {e.code}: {e.read()[:160]!r}"
            if e.code == 404:
                return None
            # 429 = Yahoo rate limit: back off properly rather than hammering it
            time.sleep((20.0 if e.code == 429 else 2.0) * (a + 1))
        except Exception as e:
            LAST_ERR["e"] = repr(e)[:200]
            time.sleep(2.0 * (a + 1))
    return None


def yahoo(sym):
    """{'meta':{...}, 'px':{date: close}, 'div':{date: amount}} or None."""
    q = urllib.parse.quote(sym)
    now = int(time.time())
    j = None
    for host, ua, span in (("query1", UA, f"period1={now - 20 * 366 * 86400}&period2={now}"),
                           ("query2", UA_ALT, "range=max"),
                           ("query1", UA_ALT, "range=10y")):
        j = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{q}?{span}&interval=1d&events=div%7Csplit",
                     ua=ua, attempts=2)
        if j and (j.get("chart") or {}).get("result"):
            break
        if j and (j.get("chart") or {}).get("error"):
            LAST_ERR["e"] = str(j["chart"]["error"])[:200]
            break                     # Yahoo answered: the symbol is unknown
    time.sleep(1.0)
    try:
        res = j["chart"]["result"][0]
        meta = res.get("meta", {})
        px = {}
        for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c is None or c <= 0:
                continue
            # ASX bars are stamped at the local open; shifting by gmtoffset gives the local date.
            d = dt.datetime.utcfromtimestamp(t + meta.get("gmtoffset", 0)).strftime("%Y-%m-%d")
            px[d] = float(c)
        div = {}
        for ev in (res.get("events", {}) or {}).get("dividends", {}).values():
            d = dt.datetime.utcfromtimestamp(ev["date"] + meta.get("gmtoffset", 0)).strftime("%Y-%m-%d")
            div[d] = div.get(d, 0.0) + float(ev["amount"])
        if not px:
            return None
        return {"meta": {k: meta.get(k) for k in ("symbol", "longName", "shortName", "currency",
                                                   "exchangeName", "fullExchangeName", "firstTradeDate",
                                                   "regularMarketPrice")},
                "px": px, "div": div}
    except Exception:
        return None


def fetch(sym):
    """Fresh pull, falling back to the last good cache file if Yahoo fails today."""
    f = PX / (sym.replace("^", "_").replace("=", "_") + ".json")
    got = yahoo(sym)
    if got:
        f.write_text(json.dumps(got))
        return got, False
    if f.exists():
        return json.loads(f.read_text()), True
    return None, False


# ------------------------------------------------------------- series math
def tr_index(px, div):
    """Distributions-reinvested index (base 100) from closes + cash distributions."""
    dates = sorted(px)
    out, prev, v = {}, None, 100.0
    for d in dates:
        c = px[d]
        if prev is not None:
            v *= (c + div.get(d, 0.0)) / prev
        out[d] = v
        prev = c
    # a distribution whose ex-date fell on a non-trading day: apply on the next bar
    orphan = [d for d in div if d not in px]
    if orphan:
        out, prev, v, pend = {}, None, 100.0, 0.0
        od = sorted(orphan)
        for d in dates:
            while od and od[0] <= d:
                pend += div[od.pop(0)]
            c = px[d]
            if prev is not None:
                v *= (c + div.get(d, 0.0) + pend) / prev
                pend = 0.0
            out[d] = v
            prev = c
    return out


def convert(series, fx):
    """USD series -> AUD using AUDUSD (USD per 1 AUD), forward-filling FX."""
    fxd = sorted(fx)
    out, j, last = {}, 0, None
    for d in sorted(series):
        while j < len(fxd) and fxd[j] <= d:
            last = fx[fxd[j]]
            j += 1
        if last:
            out[d] = series[d] / last
    return out


def at_or_before(dates, s, d):
    """Value of s on the last date <= d (dates is sorted keys of s)."""
    lo, hi = 0, len(dates) - 1
    if hi < 0 or dates[0] > d:
        return None, None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if dates[mid] <= d:
            lo = mid
        else:
            hi = mid - 1
    return dates[lo], s[dates[lo]]


def minus_months(d, n):
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30,
                      31, 31, 30, 31, 30, 31][m - 1])
    return dt.date(y, m, day)


PERIODS = [("1d", None), ("1w", 7), ("1m", 1), ("3m", 3), ("6m", 6), ("ytd", "ytd"),
           ("1y", 12), ("3y", 36), ("5y", 60), ("10y", 120), ("si", "si")]


def metrics(s, asof):
    dates = sorted(s)
    if not dates:
        return None
    end_d, end_v = at_or_before(dates, s, asof)
    if end_d is None:
        return None
    ad = dt.date.fromisoformat(asof)
    first = dates[0]
    r = {}
    for key, p in PERIODS:
        if key == "1d":
            i = dates.index(end_d)
            r[key] = (end_v / s[dates[i - 1]] - 1) if i > 0 else None
            continue
        if p == "si":
            start = first
        elif p == "ytd":
            start = f"{ad.year - 1}-12-31"
        elif key == "1w":
            start = (ad - dt.timedelta(days=7)).isoformat()
        else:
            start = minus_months(ad, p).isoformat()
        if start < first:
            r[key] = None
            continue
        sd, sv = at_or_before(dates, s, start)
        if sd is None or not sv:
            r[key] = None
            continue
        tot = end_v / sv - 1
        yrs = (dt.date.fromisoformat(end_d) - dt.date.fromisoformat(sd)).days / 365.25
        # 3y / 5y / 10y / since-inception (if > 1 yr) are shown per annum
        if key in ("3y", "5y", "10y") or (key == "si" and yrs > 1):
            tot = (1 + tot) ** (1 / yrs) - 1 if yrs > 0 else None
        r[key] = tot
    # risk: 1y annualised vol of daily returns, 3y max drawdown
    y1 = minus_months(ad, 12).isoformat()
    w = [s[d] for d in dates if y1 <= d <= end_d]
    rets = [math.log(b / a) for a, b in zip(w, w[1:]) if a > 0 and b > 0]
    vol = (sum((x - sum(rets) / len(rets)) ** 2 for x in rets) / (len(rets) - 1)) ** 0.5 * math.sqrt(252) \
        if len(rets) > 150 else None
    y3 = minus_months(ad, 36).isoformat()
    peak, mdd = None, 0.0
    for d in dates:
        if d < y3 or d > end_d:
            continue
        v = s[d]
        peak = v if peak is None or v > peak else peak
        mdd = min(mdd, v / peak - 1)
    return {"ret": r, "vol1y": vol, "mdd3y": mdd if first <= y3 else None,
            "first": first, "last": end_d}


def thin(s):
    """Daily points for the last ~2 years, Friday-ish weekly before that (keeps the page light)."""
    dates = sorted(s)
    if not dates:
        return []
    cut = (dt.date.fromisoformat(dates[-1]) - dt.timedelta(days=760)).isoformat()
    out, lastwk = [], None
    for d in dates:
        if d >= cut:
            out.append([d, round(s[d], 4)])
        else:
            wk = dt.date.fromisoformat(d).isocalendar()[:2]
            if wk != lastwk:
                out.append([d, round(s[d], 4)])
                lastwk = wk
    return out


def jumps(s):
    ds = sorted(s)
    return [[b, round(s[b] / s[a] - 1, 4)] for a, b in zip(ds, ds[1:]) if abs(s[b] / s[a] - 1) > JUMP]


# ------------------------------------------------------------------- main
def main():
    uni = json.loads((ROOT / "universe.json").read_text())
    status, rows, series = [], [], {}

    def resolve(f):
        # Yahoo lists both ASX and Cboe Australia quotes under .AX for most funds;
        # try .XA as a fallback for Cboe-only codes.
        for suf in (".AX", ".XA"):
            got, stale = fetch(f["t"] + suf)
            if got:
                return f["t"] + suf, got, stale
        return None, None, False

    for f in uni["funds"]:
        sym, got, cached = resolve(f)
        st = {"t": f["t"], "n": f["n"]}
        if not got:
            st["status"] = "no_data"
            st["err"] = LAST_ERR.get("e")
            status.append(st)
            print(f"  -- {f['t']:6s} no data  ({st['err']})")
            continue
        name = " ".join(str(got["meta"].get(k) or "") for k in ("longName", "shortName")).lower()
        st.update(sym=sym, yahoo_name=got["meta"].get("longName") or got["meta"].get("shortName"),
                  first=min(got["px"]), last=max(got["px"]), cached=cached)
        if f.get("kw") and f["kw"] not in name:
            st["status"] = "name_mismatch"
            status.append(st)
            print(f"  !! {f['t']:6s} name mismatch: {st['yahoo_name']}")
            continue
        s = tr_index(got["px"], got["div"])
        st["status"] = "ok"
        st["jumps"] = jumps(s)
        st["n_dists"] = len(got["div"])
        status.append(st)
        series[f["t"]] = s
        rows.append({**{k: f.get(k) for k in ("t", "n", "m", "g", "hedged", "passive", "style")},
                     "region": f.get("region", "global"), "kind": "fund", "sym": sym,
                     "price": got["px"][max(got["px"])], "dists_12m": round(sum(
                         v for d, v in got["div"].items()
                         if d >= minus_months(dt.date.today(), 12).isoformat()), 4)})
        print(f"  ok {f['t']:6s} {sym:9s} {st['first']}..{st['last']}  {st['yahoo_name']}")

    for b in uni["benchmarks"]:
        got, cached = fetch(b["sym"])
        st = {"t": b["id"], "n": b["n"], "sym": b["sym"]}
        if not got:
            st["status"] = "no_data"
            status.append(st)
            continue
        s = tr_index(got["px"], got["div"]) if b.get("tr") else {d: v for d, v in got["px"].items()}
        if b.get("fx"):
            fx, _ = fetch(b["fx"])
            if not fx:
                st["status"] = "no_fx"
                status.append(st)
                continue
            s = convert(s, fx["px"])
        st.update(status="ok", first=min(s), last=max(s), cached=cached, jumps=jumps(s))
        status.append(st)
        series[b["id"]] = s
        rows.append({"t": b["id"], "n": b["n"], "m": "Benchmark", "g": ["benchmark"], "kind": "benchmark",
                     "note": b.get("note"), "sym": b["sym"], "region": "-"})
        print(f"  ok {b['id']:9s} {b['sym']:9s} {st['first']}..{st['last']}")

    if not any(r["kind"] == "fund" for r in rows):
        (DATA / "status.json").write_text(json.dumps({"funds": status}, indent=1))
        raise SystemExit("No fund prices at all - Yahoo unreachable? See data/status.json")
    # The table's "as at" date = the latest ASX close any fund has.
    asof = max(max(series[r["t"]]) for r in rows if r["kind"] == "fund")
    for r in rows:
        m = metrics(series[r["t"]], asof)
        r.update(m or {})
        last = r.get("last")
        r["stale"] = bool(last and (dt.date.fromisoformat(asof) - dt.date.fromisoformat(last)).days > 6)

    out = {"asof": asof, "generated": dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
           "periods": [p for p, _ in PERIODS], "rows": rows,
           "series": {k: thin(v) for k, v in series.items()}}
    (DATA / "site.json").write_text(json.dumps(out, separators=(",", ":")))
    (DATA / "status.json").write_text(json.dumps({"asof": asof, "funds": status}, indent=1))
    tpl = (ROOT / "scripts" / "template.html").read_text()
    (ROOT / "index.html").write_text(tpl.replace("/*__DATA__*/null", json.dumps(out, separators=(",", ":"))))
    ok = sum(1 for s in status if s["status"] == "ok")
    print(f"as at {asof}: {ok}/{len(status)} series ok -> index.html")


if __name__ == "__main__":
    main()
