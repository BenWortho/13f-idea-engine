#!/usr/bin/env python3
"""
Find exchange-quoted funds that are NOT yet in universe.json, so the peer group
stays complete as new active ETFs list.

Reads Cboe Australia's monthly "Australian Funds Market Report" (it covers every
exchange-quoted fund in Australia, on the ASX and Cboe). Pulls lines that look like
active global equity or impact/ethical/sustainable funds and writes candidates
to data/discovery.json for a human to review. Never edits the universe itself.

Needs: pip install pypdf
"""

import datetime as dt
import io
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
CBOE = "https://cdn.cboe.com/resources/au/reports/funds_monthly/Monthly-Funds-Report-{y}-{m:02d}.pdf"

GLOBAL = re.compile(r"global|international|world|emerging|asia|overseas|ex[- ]?australia|china|india|japan|europe", re.I)
ACTIVE = re.compile(r"active|managed fund|quoted managed|complex etf|\bfund\b", re.I)
IMPACT = re.compile(r"impact|ethic|sustainab|esg|responsib|climate|clean|better future|transition|net zero|sri\b", re.I)
SKIP = re.compile(r"bond|credit|income|fixed|cash|hybrid|property|reit|infrastructure|gold|commodit|currency fund|"
                  r"bitcoin|ethereum|crypto|loan|treasury|multi[- ]?asset|balanced|growth fund ?- ?diversified", re.I)
CODE = re.compile(r"\b([A-Z][A-Z0-9]{2,5})\b")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def latest_report():
    d = dt.date.today()
    for back in range(0, 6):
        y, m = d.year, d.month - back
        while m <= 0:
            m += 12
            y -= 1
        url = CBOE.format(y=y, m=m)
        try:
            return url, get(url)
        except Exception:
            continue
    return None, None


def main():
    from pypdf import PdfReader
    uni = json.loads((ROOT / "universe.json").read_text())
    known = {f["t"] for f in uni["funds"]}
    url, pdf = latest_report()
    out = {"source": url, "generated": dt.datetime.utcnow().isoformat(timespec="minutes"),
           "active_global": [], "impact": [], "raw_lines": 0}
    if not pdf:
        out["error"] = "could not download a Cboe monthly funds report"
        (ROOT / "data" / "discovery.json").write_text(json.dumps(out, indent=1))
        print(out["error"])
        return
    text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out["raw_lines"] = len(lines)
    # every line mentioning "active", kept so the parser can be checked by eye
    out["active_lines"] = [l[:220] for l in lines if re.search(r"active", l, re.I)][:800]
    seen = set()
    for l in lines:
        codes = [c for c in CODE.findall(l) if not c.isdigit() and c not in ("ETF", "ASX", "CBOE", "AUD", "USD",
                                                                              "MSCI", "ESG", "FUND", "THE", "ETMF")]
        if not codes:
            continue
        code = codes[0]
        rec = {"code": code, "known": code in known, "line": l[:220]}
        if IMPACT.search(l) and code not in seen:
            out["impact"].append(rec)
            seen.add(code)
        elif GLOBAL.search(l) and ACTIVE.search(l) and not SKIP.search(l) and code not in seen:
            out["active_global"].append(rec)
            seen.add(code)
    (ROOT / "data" / "discovery.json").write_text(json.dumps(out, indent=1))
    new = [r for r in out["active_global"] + out["impact"] if not r["known"]]
    print(f"{url}: {len(lines)} lines, {len(out['active_global'])} active-global-ish, "
          f"{len(out['impact'])} impact-ish, {len(new)} not in universe")
    for r in new:
        print("  NEW?", r["code"], "|", r["line"])


if __name__ == "__main__":
    main()
