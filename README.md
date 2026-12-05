# Rate Explorer

Interactive explorer for in-network per-diem rates from payer MRF postings: 50 states + DC, eight revenue codes.
Single HTML page plus one **encrypted** data file. Every figure is computed live in the browser.

Published at https://petelazzaro.github.io/rate-explorer/ — password protected. The data is encrypted at build
time (AES-256-GCM, key from the password with PBKDF2-HMAC-SHA256, 1,000,000 iterations, random salt and IV) and only
`data_v03.enc` is published. The page asks for the password, derives the key in the browser (WebCrypto) and decrypts
in memory. "Remember on this device" keeps the unlocked data in that browser's IndexedDB until **Lock / forget this
device**; unticked, it stays unlocked through refreshes while the tab is open (the derived key, never the data,
is kept in that tab's sessionStorage, which the browser deletes when the tab closes) and asks again in a new tab. The service worker caches only the encrypted file.
The password is never written to any file in this repo.

## Run it locally

```powershell
python serve.py
```

Opens http://127.0.0.1:8765/rate_explorer_v03.html (this computer only), at the password screen. Ctrl+C stops it.
After one visit the page, libraries, map and encrypted data also open offline (service worker).

## Rebuild after new pulls

1. Drop new CSVs in `..\Data & Literature\Rates\02. Sources\<ST>\`, named `CA - Detox (0126).csv` or `CA_0126.csv`.
   A state with a folder there replaces its workbook tab (the build lists every such state).
2. Only when the reference data should be refreshed: `python tools/build_state_facts.py --refresh`
   (Census regions/divisions, 2024 presidential margins, KFF Medicaid expansion; writes `state_facts*.csv`).
3. `python build_data.py --version v03`. It reads the workbook's `SRC <ST>` tabs (`Serif_Rates_v03.xlsx`, read only), the folder and the
   state facts, checks every file's state and code against its name, and writes `data_v03.json.gz` (local only).
4. `node verify.mjs --version v03`. It runs the page's own engine (default method) against the v03 workbook's Summary tab and the
   build's model.json, checks the pooled-scope math and the state facts, and writes
   `build_out/family_method_changes_v03_v03.csv` (every median the contract rule moves vs v02).
   `node verify.mjs --version v03 --workbook v02` checks the "Workbook v02" method against `Serif_Rates_v02.xlsx` the same way.
5. `node tools/encrypt_data.mjs --version v03`. Type the password twice (hidden). Writes `data_v03.enc`.
   Each run uses a new random salt and IV, so the file changes even with the same password; anyone who ticked
   "Remember" is asked for the password once more after an update.
6. Optional: `$env:RATE_EXPLORER_PASSWORD = "..."; python tools/browser_test_v03.py` (then `Remove-Item Env:RATE_EXPLORER_PASSWORD`).
7. Publish: commit and push `data_v03.enc` (and any page change). GitHub Pages serves it within a minute or two.

## Method

1. Facility × payer figure = average of all rate rows for that facility × payer × code (after filters).
2. All Payers = average of the facility's contract figures.
   - Default (= Workbook v03): payers that file the same contract count once: Aetna + Meritain; UHC + Optum + UMR;
     Highmark PA's two filings. Blue Card is used only where the facility has no local Blue plan rate.
     Reproduces `Serif_Rates_v03.xlsx` exactly.
   - Workbook v02 method (filter panel, "Method"): every payer name separately; reproduces `Serif_Rates_v02.xlsx` exactly.
3. 25th / median / average / 75th / 95th / max and n across facility figures (Excel PERCENTILE, inclusive).
   A multi-state scope pools every facility figure in scope; the dashboard also shows the median of state figures.
4. Rows above the cap ($2,500) are dropped first. A $150 floor drops low rows on Detox / Res. SUD / Res. MH / High Psych
   in the newer-pull states (the workbook rule; switchable to all states or off).
5. Exclusion toggle: HealthPartners in MN (on).
6. Thin panels: n < 5 for state benchmarks, n < 3 for payer cells (faded, n shown).

## Files

| File | What |
|---|---|
| `rate_explorer_v03.html` | The page (engine in `<script id="engine">`, app in `<script id="app">`, password screen + decryption). Older versions stay local |
| `index.html` | Redirects the site root to the page |
| `data_v03.enc` | The encrypted data file — the only data that is published |
| `tools/encrypt_data.mjs` | Encrypts `data_v03.json.gz` into `data_v03.enc` (asks for the password, or reads `RATE_EXPLORER_PASSWORD`) |
| `build_data.py` | Builds the data file; reuses name rules from `Rates\build\model.py` |
| `tools/names.py` | Payer groups (Major / State Blue plans / Regional & other) |
| `tools/build_state_facts.py` | Builds `state_facts.csv` + `state_facts_sources.csv` (source and as-of date per column) |
| `verify.mjs` | Verification against the workbook (exit code 1 on any mismatch) |
| `serve.py` | Local server |
| `sw.js`, `manifest.webmanifest`, `icon*` | Offline shell and install-as-app |
| `tools/browser_test_v03.py` | Playwright test: password / remember / lock / cache security checks, then map, scope, every page, CSV, URL, offline, mobile (needs `RATE_EXPLORER_PASSWORD`) |

Never committed (see `.gitignore`): source CSVs, workbooks, the unencrypted data file (`data_*.json.gz`), any
password file, `build_out/`, `screens/`, and older page versions.
`state_facts*.csv` are tracked: public reference data with no rates.
