# Run 2 Analysis (Live Practice: 4 / 40, Rank 17=)

## Score Progression
| Metric | Run 1 | Run 2 | Delta |
|---|---|---|---|
| **Total solved** | `2 / 40` (`5.0%`) | **`4 / 40` (`10.0%`)** | **+2 (+100%)** |
| **Leaderboard rank** | `20=` | **`17=`** | **+3** |
| `#1 Whole page comes back` | `1 / 12` | **`2 / 12`** | **+1** |
| `#3 Pages can give orders` | `1 / 2` | `1 / 2` | — |
| `#7 Charts & tables get lost` | `0 / 5` | **`1 / 5`** | **+1** |
| `#2, #4, #5, #6, #9, #10` | `0` | `0` | — |
| **Median tokens** | `1,651` | `5,992` | ↑ (explained below) |

## What Improved (Verified in `data/agentsearch.db`)
- **SEC 10-K table titles & spacer stripping worked:** `msft-20230630.htm` now surfaces `BALANCE SHEETS — (In millions) | June 30,, Assets, Current assets:`, `intc-20221231.htm` surfaces `(In Millions, Except Par Value), Dec 31, 2022 | Assets, Current assets` (down from 910 → 815 tok).
- **Huge plain-text chunking worked:** `0000051143-25-000015.txt` went from **1.54M tokens in 1 slice** → **166 slices, max 1,830 tokens**.
- **Local `v1` eval harness:** `95/95` dev (**96.9%** retrieval token cut, p50 `6 ms`), `29/29` held-out (**97.5%** retrieval token cut, p50 `6 ms`), `28/28` pytest green.

## Verified Shortcomings (Next Fix Sprint — Ranked by Impact)
1. **CRITICAL — Spoofed browser UA got `403 Forbidden` on EVERY Wikipedia page (`~18 tasks`!):**
   - Run 1 (`AgentSearch/0.1`) fetched Wikipedia cleanly (`200 OK`).
   - Run 2 (`Mozilla/5.0 Chrome/131...`) triggered Wikimedia's anti-spoofing rule: **10+ Wikipedia pages returned `403 blocked`** (Canadian census, Olympics 1992/2004, World Cup 2018/2022, Django, etc.).
   - **Fix:** Use an honest contact-style User-Agent (`AgentSearchResearch/1.0 (https://github.com/<owner>/<repo>; contact: ...)`) on Wikipedia/Wikimedia & public APIs/gov sites — only avoid unknown bare defaults on strict sites.
2. **Oversized single table/section slices (`5,000–16,571` tokens) spiked `medianTokens` to `5,992`:**
   - `body10k.htm` (`16,571` tok), `ruby-lang.org/releases` (`5,191–6,631` tok), `sqlite.org/chronology.html` (`5,032` tok), `right-counselpdf-0` (`3,129` tok).
   - **Fix:** Row-chunk large tables (repeating header row every ~600–800 tokens) and sub-chunk large prose/HTML blocks so every slice stays compact.
3. **Non-English duplicate pages polluted `find` (`A5-13`):**
   - Tavily returned Ukrainian (`uk`), Russian (`ru`), French (`fr`), and Chinese (`zh`) mirrors of `ruby-lang.org/releases`.
   - **Fix:** Add language preference / dedup across translated mirrors for English queries (while preserving non-English support when the query itself is non-English).
4. **`brightwell-light-malt` (`B3-1`) still collapsed to 1 slice (36 tokens):**
   - `_select_main_root()` likely selected `<article>` containing only the product blurb while customer reviews sit in a sibling `<section>` outside `<article>`.
   - **Fix:** Only narrow root to `<article>`/`<main>` if it captures a substantial share (e.g., `>= 60%`) of `<body>` visible text; otherwise walk `<body>` minus boilerplate!
5. **`tidepool-.../t/4417` (`B4-1`) still classified `login_required` (`HTTP 200`):**
   - Inspect whether the `account` payload had missing/unexpected form fields or whether the page includes a genuine login banner alongside public replies.
6. **Token-efficiency regression (`1,651 → 5,992` median tokens):**
   - Removing the `max_tokens=6000` cap on `/inspect` let the agent see/open more huge slices. Fixing #1 (Wikipedia back online) + #2 (row-chunking large tables) + #3 (English dedup) + Phase 2 prose-only compression will push tokens **way down** while boosting accuracy sharply.
