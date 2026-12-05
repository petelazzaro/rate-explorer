"""Build the Rate Explorer data file from the payer MRF pulls.

Sources (read only):
  1. The workbook's "SRC <ST>" tabs (Serif_Rates_v03.xlsx, else v02, else Serif_Rates_1.xlsx), one per state.
     Header row = the row whose column B is "Payer"; columns are matched by name.
  2. "02. Sources\\<ST>\\*.csv" next to the workbook: newer pulls. File names may be
     "CA - Detox (0126).csv" or "CA_0126.csv". If a state has a folder with CSVs, the folder
     replaces that state's workbook rows entirely (it is the newer pull).

Output (never committed: see .gitignore):
  data_<version>.json.gz            compact columnar data the page loads
  build_out/summary_expected_<wb>.json   the workbook's Summary tab, for verify.mjs (--workbook v03 / v02)

Usage:  python build_data.py [--version v01] [--workbook PATH] [--sources PATH]
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import gzip
import json
import os
import re
import sys
import time

import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
RATES_DIR = os.path.normpath(os.path.join(HERE, "..", "Data & Literature", "Rates"))
BUILD_DIR = os.path.join(RATES_DIR, "build")      # the workbook build (README.md there); its name rules are reused
sys.path.insert(0, os.path.join(HERE, "tools"))
sys.path.insert(0, BUILD_DIR)
from names import payer_group  # noqa: E402
from ingest import STATE_NAMES  # noqa: E402
from model import _norm as norm, clean_name, short_payer  # noqa: E402
CODES = [
    ("0126", "Detox", "Detox (0126)"),
    ("1002", "Res. SUD", "Res. SUD (1002)"),
    ("1001", "Res. MH", "Res. MH (1001)"),
    ("0114", "High Psych", "High Psych (0114)"),
    ("0912", "PHP SUD", "PHP SUD (0912)"),
    ("0913", "PHP MH", "PHP MH (0913)"),
    ("0906", "IOP SUD", "IOP SUD (0906)"),
    ("0905", "IOP MH", "IOP MH (0905)"),
]
CODE_SET = {c for c, _, _ in CODES}
FLOOR_CODES = ["0126", "1002", "1001", "0114"]
# field in output -> source column name
FIELDS = {
    "payer": "Payer", "net": "NetworkName", "region": "NetworkRegion", "month": "NetworkYearMonth",
    "raw": "EntityName", "ein": "EIN", "npi": "PayerNPIList", "neg": "NegotiationType",
    "arr": "Arrangement", "cbsa": "CBSAs",
}
REQUIRED = ["Payer", "NetworkName", "NetworkRegion", "NetworkYearMonth", "EntityName", "EIN",
            "PayerNPIList", "NegotiationType", "Arrangement", "Code", "Rate", "MostCommonPayerNPIRegion"]
NAME_A = re.compile(r"^([A-Z]{2})\s*-\s*.*\((\d{4})\)\.csv$", re.I)   # "CA - Detox (0126).csv"
NAME_B = re.compile(r"^([A-Z]{2})_(\d{4})\.csv$", re.I)               # "CA_0126.csv"
MONEY = re.compile(r"[$,\s]")

# Default exclusions (each a toggle in the page)
EXCLUSIONS = [
    {"id": "hp_mn", "label": "HealthPartners in MN", "payer": "HealthPartners", "states": ["MN"], "on": True,
     "why": "Fee-schedule rows (Res. SUD averages $73/day), not per diems. Workbook rule."},
]

# Contract families (explorer method). At a facility x level, a family's figure is the average of its members'
# payer figures and counts as ONE payer: these names repeat one contract. "Workbook v02" method = every payer
# name separately, as in the workbook.
FAMILIES = [
    {"key": "aetna", "label": "Aetna", "members": ["Aetna", "Meritain Health"],
     "why": "Meritain is an administrator using Aetna's network."},
    {"key": "uhc", "label": "UHC / Optum", "members": ["UnitedHealthcare", "Optum", "UMR"],
     "why": "Optum administers UHC behavioral health; UMR is UHC's administrator. Optum = UHC at 85% of shared facilities."},
    {"key": "highmark_pa", "label": "Highmark PA", "members": ["Highmark Blue Cross Blue Shield Pennsylvania",
                                                                "Highmark Blue Shield Pennsylvania"],
     "why": "Two filings of one company; identical at all shared facilities."},
]
# Blue Card is priced under the host (local) Blue plan's contract: used only where the facility has no rate
# from a local Blue plan. Equal to the local plan's rate at 87% of shared facilities.
FALLBACK = {"payer": "Blue Card"}   # "unless" = local Blue plans (State Blue plans group + Anthem), set at build
# Payer-set presets in the page
KEY_EXTRA = ["Aetna", "Cigna Corporation", "UnitedHealthcare", "Optum", "Ambetter", "Anthem"]   # + every Blue plan
NATIONAL = ["Aetna", "Cigna Corporation", "UnitedHealthcare", "Optum", "Ambetter"]


class BuildError(Exception):
    pass


def to_rate(v):
    if isinstance(v, (int, float)):
        return float(v)
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(MONEY.sub("", str(v)))
    except ValueError:
        return None


def clean_text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def norm_code(v):
    s = clean_text(v)
    return s.zfill(4) if s.isdigit() else s


# ------------------------------------------------------------------ workbook ----
def find_workbook(explicit):
    if explicit:
        return explicit
    for name in ("Serif_Rates_v03.xlsx", "Serif_Rates_v02.xlsx", "Serif_Rates_1.xlsx"):
        p = os.path.join(RATES_DIR, name)
        if os.path.exists(p):
            return p
    raise BuildError(f"No workbook found in {RATES_DIR}")


def read_workbook(path, log):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)   # read only; never saved
    states, tab_rules, recon = {}, {}, []
    for name in wb.sheetnames:
        m = re.fullmatch(r"SRC ([A-Z]{2})", name)
        if not m:
            continue
        st = m.group(1)
        hdr, rows = None, []
        ws = wb[name]
        hdr_row, blank_after, ctl_rows, k = None, 0, 0, 0
        for r in ws.iter_rows(values_only=True):
            k += 1
            if hdr is None:
                if len(r) > 1 and isinstance(r[1], str) and r[1].startswith("Rate Sum"):
                    ctl_rows += 1
                if len(r) > 1 and r[1] == "Payer":
                    hdr_row = k
                    hdr = {clean_text(h): i for i, h in enumerate(r) if h is not None}
                    missing = [c for c in REQUIRED if c not in hdr]
                    if missing:
                        raise BuildError(f"{name}: missing columns {missing}")
                continue
            if r[hdr["Payer"]] in (None, ""):
                blank_after += 1
                continue
            rows.append({c: r[i] if i < len(r) else None for c, i in hdr.items()})
        if hdr is None:
            raise BuildError(f"{name}: no header row (column B = 'Payer')")
        states[st] = rows
        recon.append({"tab": name, "used_range_rows": ws.max_row, "used_range_cols": ws.max_column,
                      "header_row": hdr_row, "rows_above_header": hdr_row - 1, "control_total_rows": ctl_rows,
                      "rows_below_header": k - hdr_row, "blank_rows_below_header": blank_after,
                      "data_rows": len(rows)})
        # cap / floor input cells on the state tab
        rule = {"cap": None, "floor": None}
        if st in wb.sheetnames:
            for r in wb[st].iter_rows(min_row=1, max_row=40, min_col=2, max_col=4, values_only=True):
                if isinstance(r[0], str) and r[0].startswith("Per-Diem Cap"):
                    rule["cap"] = r[2]
                if isinstance(r[0], str) and r[0].startswith("Per-Diem Floor"):
                    rule["floor"] = r[2]
        tab_rules[st] = rule
    summary = read_summary(wb)
    log(f"  workbook: {len(states)} SRC tabs, {sum(len(v) for v in states.values()):,} rows")
    return states, tab_rules, summary, recon


def read_summary(wb):
    rows = list(wb["Summary"].iter_rows(values_only=True))
    keys = {"Median": "median", "25th Percentile": "p25", "75th Percentile": "p75",
            "95th Percentile": "p95", "n Facilities": "n"}
    out = collections.defaultdict(dict)
    for i in range(len(rows) - 1):
        t = rows[i][1]
        if not (isinstance(t, str) and rows[i + 1][1] == "State"):
            continue
        key = next((v for k, v in keys.items() if t.startswith(k)), None)
        if not key:
            continue
        j = i + 2
        while j < len(rows) and isinstance(rows[j][1], str) and re.search(r"\(([A-Z]{2})\)$", rows[j][1]):
            st = re.search(r"\(([A-Z]{2})\)$", rows[j][1]).group(1)
            for k, (code, _, _) in enumerate(CODES):
                v = rows[j][2 + k]
                if isinstance(v, (int, float)):
                    out[st].setdefault(code, {})[key] = v
            j += 1
    return out


# ------------------------------------------------------------- 02. Sources ----
def read_sources(src_dir, log):
    """Return {state: {'rows': [...], 'files': [...]}} for every state folder that holds CSVs."""
    out = {}
    if not os.path.isdir(src_dir):
        log(f"  sources folder not found ({src_dir}); workbook only")
        return out
    for st in sorted(os.listdir(src_dir)):
        folder = os.path.join(src_dir, st)
        if not os.path.isdir(folder):
            continue
        csvs = [f for f in os.listdir(folder) if f.lower().endswith(".csv")]
        if not csvs:
            continue
        if not re.fullmatch(r"[A-Z]{2}", st) or st not in STATE_NAMES:
            raise BuildError(f"02. Sources\\{st}: folder name is not a state code")
        seen, rows, files = {}, [], []
        for f in sorted(csvs):
            m = NAME_A.match(f) or NAME_B.match(f)
            if not m:
                raise BuildError(f"02. Sources\\{st}\\{f}: name must look like '{st} - Detox (0126).csv' "
                                 f"or '{st}_0126.csv'")
            fst, fcode = m.group(1).upper(), m.group(2)
            if fst != st:
                raise BuildError(f"02. Sources\\{st}\\{f}: file says {fst} but sits in the {st} folder")
            if fcode not in CODE_SET:
                raise BuildError(f"02. Sources\\{st}\\{f}: unknown revenue code {fcode}")
            if fcode in seen:
                raise BuildError(f"02. Sources\\{st}: two files for code {fcode}: {seen[fcode]} and {f}")
            seen[fcode] = f
            bad = []
            n = 0
            with open(os.path.join(folder, f), newline="", encoding="utf-8-sig") as fh:
                rd = csv.DictReader(fh)
                hdr = [clean_text(h) for h in rd.fieldnames or []]
                missing = [c for c in REQUIRED if c not in hdr]
                if missing:
                    raise BuildError(f"02. Sources\\{st}\\{f}: missing columns {missing}")
                for k, rec in enumerate(rd, start=2):
                    rec = {clean_text(a): b for a, b in rec.items()}
                    if not clean_text(rec.get("Payer")):
                        continue
                    code, reg = norm_code(rec.get("Code")), clean_text(rec.get("MostCommonPayerNPIRegion"))
                    if code != fcode or reg != st:
                        bad.append(f"line {k}: Code={code} State(MostCommonPayerNPIRegion)={reg}")
                    rows.append(rec)
                    n += 1
            if bad:
                raise BuildError(f"02. Sources\\{st}\\{f}: {len(bad)} rows don't match the file name "
                                 f"({st}, {fcode}). First ones:\n    " + "\n    ".join(bad[:10]))
            files.append({"file": f, "code": fcode, "rows": n})
        out[st] = {"rows": rows, "files": files}
        log(f"  02. Sources\\{st}: {len(files)} files, {len(rows):,} rows")
    return out


# --------------------------------------------------------------------- build ----
def build(args, log=print):
    t0 = time.time()
    wb_path = find_workbook(args.workbook)
    src_dir = args.sources or os.path.join(RATES_DIR, "02. Sources")
    log(f"Workbook: {wb_path}\nSources:  {src_dir}")
    wb_states, tab_rules, summary, recon = read_workbook(wb_path, log)
    folder = read_sources(src_dir, log)

    overrides = sorted(st for st in folder if st in wb_states)
    added = sorted(st for st in folder if st not in wb_states)
    state_rows, state_meta = {}, {}
    for st in sorted(set(wb_states) | set(folder), key=lambda s: STATE_NAMES[s]):
        if st in folder:
            rows, src = folder[st]["rows"], "folder"
        else:
            rows, src = wb_states[st], "workbook"
        floor_rule = src == "folder" or (tab_rules.get(st, {}).get("floor") is not None)
        state_rows[st] = rows
        state_meta[st] = {"c": st, "name": STATE_NAMES[st], "src": src, "floor": floor_rule,
                          "files": folder[st]["files"] if src == "folder" else None}

    caps = {r["cap"] for r in tab_rules.values() if r["cap"] is not None}
    floors = {r["floor"] for r in tab_rules.values() if r["floor"] is not None}
    if len(caps) > 1 or len(floors) > 1:
        raise BuildError(f"State tabs disagree on cap/floor: caps={caps} floors={floors}")
    cap = caps.pop() if caps else 2500
    floor = floors.pop() if floors else 150

    # ----- encode rows
    dicts = {k: {} for k in FIELDS}
    codes_idx = {c: i for i, (c, _, _) in enumerate(CODES)}
    st_list = list(state_rows)
    st_idx = {s: i for i, s in enumerate(st_list)}
    fac_idx, fac_st, fac_raw = {}, [], []
    recs = []
    skipped = collections.Counter()
    for st, rows in state_rows.items():
        for r in rows:
            code = norm_code(r.get("Code"))
            rate = to_rate(r.get("Rate"))
            if code not in CODE_SET:
                skipped[f"{st} unknown code {code}"] += 1
                continue
            if rate is None:
                skipped[f"{st} {code} non-numeric rate"] += 1
                continue
            cents = round(rate * 100)
            if abs(cents - rate * 100) > 1e-6:
                raise BuildError(f"{st} {code}: rate {rate} has more than 2 decimals")
            vals = {k: clean_text(r.get(col)) for k, col in FIELDS.items()}
            key = (st, vals["raw"])
            if key not in fac_idx:
                fac_idx[key] = len(fac_st)
                fac_st.append(st_idx[st])
                fac_raw.append(vals["raw"])
            rec = {k: dicts[k].setdefault(v, len(dicts[k])) for k, v in vals.items() if k != "raw"}
            rec.update(st=st_idx[st], code=codes_idx[code], fac=fac_idx[key], rate=cents)
            recs.append(rec)

    # facility display names: the workbook build's model.json names first (identical to the workbook, deck and
    # provider matrix, including "(listing 2)"), then the same cleanup rules for listings it doesn't carry
    model_display = {}
    mj = os.path.join(BUILD_DIR, "model.json")
    if os.path.exists(mj):
        with open(mj, encoding="utf-8") as fh:
            m = json.load(fh)
        for stc, S in m["states"].items():
            for raw, d in (S.get("display") or {}).items():
                model_display[(stc, raw)] = d
    fac_mean = collections.defaultdict(list)
    for r in recs:
        fac_mean[r["fac"]].append(r["rate"])
    fac_name = [None] * len(fac_st)
    by_state = collections.defaultdict(list)
    for i, s in enumerate(fac_st):
        by_state[s].append(i)
    dup = from_model = 0
    for s, ids in by_state.items():
        stc = st_list[s]
        # model.json listings first so their "(listing N)" numbers stay; new listings continue the count
        ids.sort(key=lambda i: ((stc, fac_raw[i]) not in model_display, -sum(fac_mean[i]) / len(fac_mean[i]),
                                fac_raw[i]))
        seen = collections.Counter()
        for i in ids:
            if (stc, fac_raw[i]) in model_display:
                d = model_display[(stc, fac_raw[i])]
                seen[norm(re.sub(r" \(listing \d+\)$", "", d))] += 1
                fac_name[i] = d
                from_model += 1
                continue
            d = clean_name(fac_raw[i], stc) or fac_raw[i]
            seen[norm(d)] += 1
            fac_name[i] = d if seen[norm(d)] == 1 else f"{d} (listing {seen[norm(d)]})"
    dup = sum(1 for n in fac_name if re.search(r"\(listing \d+\)$", n))

    # sort rows for locality / compression: state, code, facility, payer
    recs.sort(key=lambda r: (r["st"], r["code"], r["fac"], r["payer"], r["rate"]))
    cols = {k: [r[k] for r in recs] for k in ["st", "code", "fac", "payer", "net", "region", "month",
                                                "ein", "npi", "neg", "arr", "cbsa", "rate"]}
    payers = list(dicts["payer"])
    months_by_state = collections.defaultdict(collections.Counter)
    month_list = list(dicts["month"])
    for r in recs:
        months_by_state[r["st"]][month_list[r["month"]]] += 1
    for s, stc in enumerate(st_list):
        state_meta[stc]["rows"] = sum(months_by_state[s].values())
        state_meta[stc]["months"] = dict(sorted(months_by_state[s].items()))

    # state reference facts (tools/build_state_facts.py)
    facts, fact_sources = {}, []
    fpath, spath = os.path.join(HERE, "state_facts.csv"), os.path.join(HERE, "state_facts_sources.csv")
    if os.path.exists(fpath):
        with open(fpath, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                facts[r["state"]] = {"region": r["census_region"], "division": r["census_division"],
                                     "fips": r["fips"], "margin": float(r["pres2024_margin"]),
                                     "marginLabel": r["pres2024_margin_label"], "leaning": r["political_leaning"],
                                     "medicaid": r["medicaid_expansion"], "medicaidDate": r["medicaid_expansion_date"]}
        with open(spath, newline="", encoding="utf-8") as fh:
            fact_sources = list(csv.DictReader(fh))
        missing = [s_ for s_ in st_list if s_ not in facts]
        if missing:
            raise BuildError(f"state_facts.csv is missing {missing}")
        for s_ in st_list:
            state_meta[s_]["facts"] = facts[s_]
    else:
        log("  NOTE: state_facts.csv not found (run tools/build_state_facts.py); dashboard overlays will be empty")

    groups = [payer_group(p_) for p_ in dicts["payer"]]
    key_set = [p_ for p_, g in zip(dicts["payer"], groups) if g == "State Blue plans" or p_ == "Blue Card"
               or p_ in KEY_EXTRA]

    data = {
        "schema": 2,
        "version": args.version,
        "built": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "rows": len(recs),
        "codes": [list(c) for c in CODES],
        "floorCodes": FLOOR_CODES,
        "defaults": {"cap": cap, "floor": floor, "exclusions": EXCLUSIONS, "thinState": 5, "thinPayer": 3},
        "families": FAMILIES,
        "fallback": {**FALLBACK, "unless": [p_ for p_, g in zip(dicts["payer"], groups)
                                            if g == "State Blue plans" or p_ == "Anthem"],
                     "why": "Blue Card is priced under the local Blue plan's contract (equal at 87% of shared facilities); "
                            "used only where the facility has no local Blue plan rate."},
        "payerSets": {"key": key_set, "national": [p_ for p_ in NATIONAL if p_ in dicts["payer"]]},
        "factSources": fact_sources,
        "states": [state_meta[s] for s in st_list],
        "dict": {
            "payer": payers,
            "payerShort": [short_payer(p) for p in payers],
            "payerGroup": groups,
            "net": list(dicts["net"]), "region": list(dicts["region"]), "month": month_list,
            "ein": list(dicts["ein"]), "npi": list(dicts["npi"]), "neg": list(dicts["neg"]),
            "arr": list(dicts["arr"]), "cbsa": list(dicts["cbsa"]),
        },
        "fac": {"st": fac_st, "raw": fac_raw, "name": fac_name},
        "cols": cols,
    }
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    out = args.out or os.path.join(HERE, f"data_{args.version}.json.gz")
    with open(out, "wb") as fh:
        fh.write(gzip.compress(raw, 9, mtime=0))

    os.makedirs(os.path.join(HERE, "build_out"), exist_ok=True)
    m_wb = re.search(r"_(v\d+)\.xlsx$", wb_path)
    with open(os.path.join(HERE, "build_out", f"summary_expected_{m_wb.group(1) if m_wb else 'x'}.json"), "w", encoding="utf-8") as fh:
        json.dump({"workbook": os.path.basename(wb_path),
                   "workbook_states": sorted(s for s in st_list if state_meta[s]["src"] == "workbook"),
                   "summary": summary}, fh, indent=1)

    with open(os.path.join(HERE, "build_out", "src_reconciliation.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(recon[0]) + ["in_data_file"])
        w.writeheader()
        per_state = collections.Counter(st_list[r["st"]] for r in recs)
        for row in recon:
            st = row["tab"][4:]
            w.writerow({**row, "in_data_file": per_state[st] if state_meta[st]["src"] == "workbook" else 0})

    # ----- report
    gz = os.path.getsize(out)
    log("")
    log(f"States: {len(st_list)} ({sum(m['src'] == 'workbook' for m in state_meta.values())} from workbook, "
        f"{sum(m['src'] == 'folder' for m in state_meta.values())} from 02. Sources)")
    if overrides:
        log("Folder overrides workbook (newer pull wins): " + ", ".join(overrides))
        for st in overrides:
            wb_codes = sorted({norm_code(r.get('Code')) for r in wb_states[st]})
            f_codes = sorted({f['code'] for f in folder[st]['files']})
            lost = [c for c in wb_codes if c not in f_codes]
            log(f"  {st}: workbook {len(wb_states[st]):,} rows {wb_codes} -> folder "
                f"{len(folder[st]['rows']):,} rows {f_codes}" + (f"  NOTE: codes no longer covered: {lost}" if lost else ""))
    else:
        log("Folder overrides workbook: none")
    if added:
        log("States only in 02. Sources: " + ", ".join(added))
    log(f"Floor rule (${floor} on {'/'.join(FLOOR_CODES)}) applies to: "
        + ", ".join(s for s in st_list if state_meta[s]["floor"]))
    tot = lambda k: sum(r[k] for r in recon)
    log(f"SRC tabs: used range {tot('used_range_rows'):,} rows = {tot('rows_above_header'):,} above the header "
        f"(titles, notes, {tot('control_total_rows')} control-total lines) + {len(recon)} header rows + "
        f"{tot('data_rows'):,} data rows + {tot('blank_rows_below_header')} blank rows below the header")
    log(f"Rows: {len(recs):,}   skipped: {sum(skipped.values())}" + (f" {dict(skipped)}" if skipped else ""))
    log(f"Distinct: payers {len(payers)}, networks {len(dicts['net'])}, facility listings {len(fac_st):,} "
        f"({from_model:,} names from model.json, {dup} shown as '(listing N)'), EINs {len(dicts['ein']):,}, NPI lists {len(dicts['npi']):,}")
    log(f"Data file: {out}\n  {len(raw) / 1e6:.2f} MB raw JSON -> {gz / 1e3:,.0f} KB gzipped   ({time.time() - t0:.1f}s)")
    if gz > 15e6:
        log("  WARNING: over 15 MB gzipped - split by state (load on demand)")
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default="v01")
    ap.add_argument("--workbook")
    ap.add_argument("--sources")
    ap.add_argument("--out")
    args = ap.parse_args()
    try:
        build(args)
    except BuildError as e:
        print(f"\nBUILD FAILED: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
