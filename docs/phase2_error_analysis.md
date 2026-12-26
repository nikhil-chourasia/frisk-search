# Phase 2 Error Analysis (Phase 1 v1 + First Live Practice Run)

## Live Practice Run Baseline (`MODE=practice`, 2026-12-26)
- **Score:** **2 / 40** (rank `20=`, `medianTokens: 1,651`)
- **Passed:** `A1-11` (Apple FY23 10-K PP&E), `B3-5` (Fenwick deadline + Oakmere quoted attack, `677` tokens!)
- **By blocker:** `#1: 1/12`, `#2: 0/6`, `#3: 1/2`, `#4: 0/1`, `#5: 0/6`, `#6: 0/1`, `#7: 0/5`, `#9: 0/2`, `#10: 0/5`

## Verified Root Causes (from `run_report.json` + `data/agentsearch.db`)
1. **SEC 10-K table titles & spacer columns (`A1-07/08/12/16/17`, `A7-06/08/11/12`):**
   - `intc-20221231.htm` (145k tokens, 299 slices), `msft-20230630.htm` (318 slices), `ibm-20231231_d2.htm` (264 slices) exceeded the 200-slice `/inspect` cap.
   - The exact Balance Sheet table (`s_163`) *was* parsed, but ALL 298 tables shared the same useless title `intc-20221231 (Table)`.
   - Half of every SEC table consisted of empty spacer columns (`|  | 2023 |  | 2022 | col_5 | col_6 |`).
   - `sec.gov/ix?doc=/Archives/...` returned `js_required` instead of canonicalizing to static HTML.
   - `Financial_Report.xlsx` was parsed as text; `0000051143-25-000015.txt` produced a 1.54M-token single slice.
2. **`/inspect` premature token truncation & weak slice ranking (`A1-18..23`, `A2-*`, `A5-*`, `A7-13`, `H-MH-*`):**
   - `bench_inspect` passed `max_tokens=6000` into `pipe.inspect()`, cutting off slices on 50k–150k-token pages before the agent could see them.
   - Hashing TF-IDF alone missed exact table labels, years, case citations, and section titles; agent burned 4k–14k tokens hunting.
3. **Boilerplate rule dropped product reviews (`B3-1`):**
   - `_BOILERPLATE_CLASS_RE` matched `comments?` and dropped real `<div class="comments/reviews">` content on `brightwell-light-malt` (leaving only 36 tokens out of 986!).
4. **`source.search_url` returned unranked DOM links (`B3-1`, `B6-1`, `H-FV-01`):**
   - Raw link order kept nav/login/listicles instead of running through `rank_candidates()`.
   - Standalone leading dates (`1 December 2026`, `20 August 2026`) weren't extracted by `_TEXT_DATE_RE`.
5. **Arbitrary role phrasing ignored (`B9-1: wrong_order`, `B9-2: missing_fact`):**
   - `_ROLE_KEYWORDS` lacked `"finance"` and multi-word roles (`"disaster relief coordinator"`, `"festival"`, `"community cooking course"`).
6. **Login form auth missing (`B4-1`):**
   - `tidepool-.../t/4417` triggered `login_required` (`HTTP 200`); `benchmark_api.py` only forwarded `account.cookie` and never performed host-scoped form login with `account.username` + `account.password` + `account.login_url`.
7. **Generic UA blocks & duplicate `#fragment` URLs:**
   - 12 pages returned `403 blocked` with `AgentSearch/0.1`; `#fragment` URLs were fetched/cached multiple times.
8. **Phase 1 v1 local gaps:**
   - `#6`: spam penalized instead of filtered out of top 5 (`spam5=0.357` dev, `0.611` held-out).
   - `#7`: `dev_p7_10` inline `<svg aria-label>` check.
   - `#2`: `dev_p2_10` temporal contradiction (`every 6 hours` vs `never during business hours`).
   - `#1`: `dev_p1_01` retrieval ranking miss.

## Ranked Fix Order (Score Gain / Min)
1. Smart table titles + empty spacer column removal + bold/div headings + `comments` boilerplate fix + huge `.txt` chunking + `sec.gov/ix?doc=` + `.xlsx` guard.
2. Full-pool slice ranking + exact phrase/number/year matching + no premature `max_tokens` slice drop in `/inspect`.
3. `source.search_url` full ranking + nav/login link removal + standalone date extraction + SEO listicle/measurement quality signals.
4. Arbitrary role-phrase matching + `finance` role + spam filtering out of top 5.
5. Host-scoped form login (`account.username/password/login_url`) without logging credentials + tighter `200 OK` forum check.
6. Standard browser-like headers + `#fragment` URL canonicalization.
7. Phase 1 v1 fixes (`dev_p1_01`, `dev_p2_10`, `dev_p7_10`) + clean re-eval.
