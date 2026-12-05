"""Build state_facts.csv (+ state_facts_sources.csv): neutral reference data per state, every column sourced.

Sources are downloaded once into "Data & Literature\\Reference\\" (use --refresh to fetch again):
  census_us_regdiv.pdf                    U.S. Census Bureau, Census Regions and Divisions of the United States
  fec_2024presgeresults.xlsx              FEC, Official 2024 Presidential General Election Results (state-certified)
  mit_1976-2024-president.tab             MIT Election Data + Science Lab, U.S. President 1976-2024 (cross-check)
  kff_state_indicator_medicaid_expansion.html  KFF, Status of State Action on the Medicaid Expansion Decision

political_leaning: R if the Republican margin is >= 5 points, D-side "Blue" if the Democratic margin is >= 5,
otherwise Purple. Margin = (Trump - Harris) / total votes x 100; positive = R.

The build stops if: any state is missing a value, the FEC and MIT Trump / Harris counts move any margin by 0.01 point or more,
the Census file doesn't give 4 regions / 9 divisions / 51 states, or the KFF counts differ from its headline.

Usage: python tools/build_state_facts.py [--refresh]
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.normpath(os.path.join(HERE, "..", "Data & Literature", "Reference"))
UA = "Mozilla/5.0 (rate-explorer reference build)"
SOURCES = {
    "census": ("census_us_regdiv.pdf", "https://www2.census.gov/geo/pdfs/maps-data/maps/reference/us_regdiv.pdf"),
    "fec": ("fec_2024presgeresults.xlsx", "https://www.fec.gov/documents/5645/2024presgeresults.xlsx"),
    "mit": ("mit_1976-2024-president.tab", "https://dataverse.harvard.edu/api/access/datafile/13887042"),
    "kff": ("kff_state_indicator_medicaid_expansion.html",
            "https://www.kff.org/affordable-care-act/state-indicator/state-activity-around-expanding-medicaid-under-the-affordable-care-act/"),
}
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
BY_NAME = {v.upper(): k for k, v in STATES.items()}


class FactsError(Exception):
    pass


def fetch(key, refresh):
    name, url = SOURCES[key]
    path = os.path.join(REF, name)
    if refresh or not os.path.exists(path):
        os.makedirs(REF, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as fh:
            fh.write(r.read())
    retrieved = dt.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
    return path, url, retrieved


def census(path):
    from pypdf import PdfReader
    import logging
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    text = "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    pending, divs_pending, out = [], [], {}
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.fullmatch(r"(.+?) \((\d{2})\)", l)
        if m and m.group(1).upper() in BY_NAME:
            pending.append((BY_NAME[m.group(1).upper()], m.group(2)))
        elif re.fullmatch(r"Division \d+:", l) and i + 1 < len(lines):
            divs_pending.append((lines[i + 1], pending))
            pending = []
            i += 1
        else:
            m = re.fullmatch(r"Region \d+: (\w+)\*?", l)
            if m:
                for div, sts in divs_pending:
                    for st, fips in sts:
                        out[st] = {"census_region": m.group(1), "census_division": div, "fips": fips}
                divs_pending = []
        i += 1
    regions = {v["census_region"] for v in out.values()}
    divisions = {v["census_division"] for v in out.values()}
    if len(out) != 51 or len(regions) != 4 or len(divisions) != 9:
        raise FactsError(f"Census parse: {len(out)} states, {len(regions)} regions, {len(divisions)} divisions")
    return out


def fec(path):
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    h = {str(x).strip(): i for i, x in enumerate(rows[0]) if x}
    for need in ("STATE", "TRUMP", "HARRIS", "TOTAL VOTES"):
        if need not in h:
            raise FactsError(f"FEC file: no '{need}' column")
    out, compiled = {}, ""
    for r in rows[1:]:
        st = str(r[h["STATE"]] or "").strip()
        if st in STATES and st not in out:
            t, d, tot = (r[h["TRUMP"]] or 0), (r[h["HARRIS"]] or 0), r[h["TOTAL VOTES"]]
            out[st] = {"r": t, "d": d, "total": tot, "margin": (t - d) / tot * 100}
        for v in r:
            if isinstance(v, str) and re.fullmatch(r"[A-Z][a-z]+ \d{1,2}, \d{4}", v.strip()):
                compiled = v.strip()
    if len(out) != 51:
        raise FactsError(f"FEC file: {len(out)} states")
    return out, compiled


def mit(path):
    votes = collections.defaultdict(lambda: {"r": 0, "d": 0, "total": 0})
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["year"] != "2024" or r["state_po"] not in STATES:
                continue
            v = votes[r["state_po"]]
            v["total"] = int(r["totalvotes"])
            c = (r["candidate"] or "").upper()
            if "TRUMP" in c:
                v["r"] += int(r["candidatevotes"])
            elif "HARRIS" in c:
                v["d"] += int(r["candidatevotes"])
    return dict(votes)


def kff(path):
    s = open(path, encoding="utf-8").read()
    i = s.find('[["","Status of Medicaid Expansion Decision"')
    if i < 0:
        raise FactsError("KFF page: data table not found")
    arr, _ = json.JSONDecoder().raw_decode(s[i:])
    out, headline = {}, ""
    for row in arr[2:]:
        name = row[0]
        if name == "United States":
            headline = html.unescape(row[1]).replace("<br>", "·")
            continue
        if name.upper() in BY_NAME:
            status = row[1].strip()
            if status not in ("Adopted", "Not Adopted"):
                raise FactsError(f"KFF: unexpected status {status!r} for {name}")
            out[BY_NAME[name.upper()]] = {"status": "Adopted" if status == "Adopted" else "Not adopted",
                                         "date": row[2] if len(row) > 2 and row[2] not in ("N/A", "") else ""}
    m = re.search(r"as of ([A-Z][a-z]+ \d{4})", s)
    as_of = m.group(1) if m else ""
    m = re.search(r"Adopted: (\d+) states.*?Not Adopted: (\d+) states", headline)
    n_ad = sum(v["status"] == "Adopted" for v in out.values())
    if len(out) != 51 or not m or int(m.group(1)) != n_ad or int(m.group(2)) != 51 - n_ad:
        raise FactsError(f"KFF: {len(out)} states, {n_ad} adopted vs headline {headline!r}")
    return out, as_of, headline


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="download the sources again")
    a = ap.parse_args()
    try:
        p_c, u_c, r_c = fetch("census", a.refresh)
        p_f, u_f, r_f = fetch("fec", a.refresh)
        p_m, u_m, r_m = fetch("mit", a.refresh)
        p_k, u_k, r_k = fetch("kff", a.refresh)
        cen = census(p_c)
        fe, compiled = fec(p_f)
        mi = mit(p_m)
        kf, kff_asof, kff_head = kff(p_k)
        # cross-check: Trump and Harris vote counts must be identical. (Total votes can differ: in some states
        # MIT's total includes blank / over votes; the margin uses the FEC total, the official compilation.)
        bad, small = [], []
        for st in STATES:
            if st not in mi:
                bad.append(f"{st}: missing in MIT file")
                continue
            dr, dd = mi[st]["r"] - fe[st]["r"], mi[st]["d"] - fe[st]["d"]
            shift = abs(dr - dd) / fe[st]["total"] * 100          # margin change, same FEC denominator
            if dr or dd:
                (bad if shift >= 0.01 else small).append(f"{st}: R {dr:+,} D {dd:+,} votes (margin {shift:.4f} pt)")
        if bad:
            raise FactsError("FEC and MIT candidate votes disagree:\n  " + "\n  ".join(bad))
    except FactsError as e:
        print(f"STATE FACTS FAILED: {e}", file=sys.stderr)
        sys.exit(1)

    rows = []
    for st in sorted(STATES, key=lambda s: STATES[s]):
        m = fe[st]["margin"]
        lean = "Red" if m >= 5 else "Blue" if m <= -5 else "Purple"
        rows.append({
            "state": st, "state_name": STATES[st], "fips": cen[st]["fips"],
            "census_region": cen[st]["census_region"], "census_division": cen[st]["census_division"],
            "pres2024_margin": f"{m:+.1f}", "pres2024_margin_label": ("R" if m >= 0 else "D") + f" +{abs(m):.1f}",
            "political_leaning": lean,
            "medicaid_expansion": kf[st]["status"], "medicaid_expansion_date": kf[st]["date"],
        })
    out = os.path.join(HERE, "state_facts.csv")
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    src = [
        {"column": "census_region, census_division, fips", "source": "U.S. Census Bureau, Census Regions and Divisions of the United States",
         "url": u_c, "as_of": "Current Census Bureau definitions", "retrieved": r_c},
        {"column": "pres2024_margin, pres2024_margin_label, political_leaning",
         "source": "Federal Election Commission, Official 2024 Presidential General Election Results (popular vote from state elections offices)"
                   + (f", compiled {compiled}" if compiled else ""),
         "url": u_f, "as_of": "General election 2024-11-05", "retrieved": r_f,
         "note": "Margin = (Trump - Harris) / total votes; Red = R +5 or more, Blue = D +5 or more, Purple = under 5. "
                 "Trump and Harris vote counts cross-checked against MIT Election Data + Science Lab, U.S. President 1976-2024 (identical except a few votes in at most a handful of states; every margin within 0.01 point)."},
        {"column": "medicaid_expansion, medicaid_expansion_date", "source": "KFF, Status of State Action on the Medicaid Expansion Decision",
         "url": u_k, "as_of": kff_asof, "retrieved": r_k, "note": kff_head},
    ]
    with open(os.path.join(HERE, "state_facts_sources.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["column", "source", "url", "as_of", "retrieved", "note"])
        w.writeheader()
        w.writerows(src)
    lean = collections.Counter(r["political_leaning"] for r in rows)
    print(f"state_facts.csv: {len(rows)} states · regions {dict(collections.Counter(r['census_region'] for r in rows))}")
    print(f"  leaning {dict(lean)} · Medicaid expansion {dict(collections.Counter(r['medicaid_expansion'] for r in rows))} (KFF as of {kff_asof})")
    print("  FEC vs MIT Trump / Harris votes: " + (f"identical except {'; '.join(small)}" if small else "identical in all 51"))
    purple = [f"{r['state']} {r['pres2024_margin_label']}" for r in rows if r["political_leaning"] == "Purple"]
    print("  Purple: " + ", ".join(purple))


if __name__ == "__main__":
    main()
