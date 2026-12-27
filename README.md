# prediction-mm

A Kalshi market-making bot and the paper A/B that scores it: v1 (an
Avellaneda-Stoikov reservation price, frozen) against v2 (`src/pmm/v2/`, an edge
curve that never crosses the spread), plus the research that picks which of
Kalshi's ~13,700 series are worth quoting.

**Status: paper only, not profitable, do not go live.** Eight v1 paper sessions in
April 2026 lost about $130 over ~4,400 fills. The A/B has run since 2026-09-25
(phase 3 since 2026-11-04); both v2 arms are behind v1, and the reported v2 P&L
understates the loss (Future work 1).

## Run

Keys live in `~/.config/prediction-mm/`, never in the repo.

```bash
cd ~/personal/prediction-mm
alias pmmpy='env -u PYTHONPATH /opt/local/bin/python3.13'

env PYTHONPATH=src /opt/local/bin/python3.13 -m pytest -q   # unit tests
pmmpy scripts/test_auth.py              # read-only auth smoke test
pmmpy scripts/sector_scan.py            # full universe scan (~13.7k series, ~1h)
pmmpy scripts/fast_scan.py              # quicker series pull
pmmpy scripts/collect_snapshots.py      # orderbook snapshots
pmmpy scripts/run_trader.py --duration 3600   # v1, PAPER, one hour
pmmpy scripts/status_tick.py            # one-shot status of the paper portfolio
```

`scripts/pnl_tracker.py` is a daemon that appends a row a minute and never exits;
import `snapshot()` from it for a one-shot read. Offline studies of the A/B
records: `research/restate.py`, `research/queue_study.py`, `research/fill_decomp.py`.

`scripts/run_trader.py --live` places real orders with real money. It needs the
flag, a key with trade scope and `GO` typed at a prompt; `TraderConfig.dry_run`
defaults to `True`. `pmm.v2` has no order path at all. Known live-mode bugs in v1:
`LiveExecutor.reconcile_fills` re-adds a partially filled order's fill every cycle
(no dedup on fill id); `TraderRunner.flatten_market` prices off `mid +/- 2c` and
can rest instead of flattening; the daily stop loss reads realized PnL only.

| path | purpose |
|---|---|
| `src/pmm/kalshi/` | RSA-PSS signing and a read-only REST client |
| `src/pmm/trader/` | v1: `runner`, `quoter`, `risk`, `executor`; shared with v2: `config`, `events_calendar`, `fees`, `position`, `schedule`, `subsector_tuning`, `universe` |
| `src/pmm/v2/` | `engine`, `quote`, `fairvalue`, `stream`, `venue` (paper) |
| `src/pmm/analysis/taxonomy.py` | ticker/title -> one of ~105 subsectors |
| `scripts/session.py`, `paper_launch.py`, `run_v2.py` | daily session controller and arm launchers |
| `scripts/ab_report.py`, `run_report.sh` | score, validate and push `predictions/kalshi_mm_paper.json` |
| `archive/phase1`, `archive/phase2` | raw records, final reports and a README each |
| `docs/` | theory, strategy, venues, per-subsector stat sheets, `trader_guide.md` |

## Paper A/B (phase 3 since 2026-11-04)

| arm | code | universe | fair value |
|---|---|---|---|
| `baseline` | v1, frozen at tag `paper-ab-baseline`, run from `.worktrees/baseline` | `TARGET_SUBSECTORS` | touch mid (AS) |
| `v2_niche` | `src/pmm/v2/` | the same | depth-weighted Kalshi mid |
| `v2_crypto` | `src/pmm/v2/` | KXBTCD / KXETHD hourly strikes | Binance binary model anchored to the Kalshi book |
| `v2_niche_micro` | as `v2_niche` | | plus Kalshi microprice minus mid (top 3 levels) |
| `v2_crypto_ref` | `v2_crypto` restarted flat, the skew arms' control | | |
| `v2_crypto_bookskew` | as `v2_crypto_ref` | | plus the Kalshi-book tilt |
| `v2_crypto_spotskew` | as `v2_crypto_ref` | | priced at the spot Binance's top-20 book leans toward |
| `v2_crypto_skew` | as `v2_crypto_ref` | | both tilts |

- **v2 rules.** Never crosses: an edge curve in cents (base + volatility + days to
  resolution + inventory skew) moves both quotes until the reducing side quotes
  through fair value; the rest is held to resolution and settled off Kalshi's
  `result`. Game windows, blackouts and the calendar switch a market to
  reduce-only. Crypto nets dollar delta across an underlying's strikes; niche caps
  gross contracts per event. Books and trades come off the Kalshi websocket.
  Phase 3: an arm goes reduce-only once its position could not be unwound in time
  (5x the time to trade it at 10% of volume) and rests the remainder at the touch,
  to close only, in a final window.
- **Paper venue** (`v2/venue.py`): queue behind the size at its own price, 0.5s
  ack/cancel latency, whole-contract fills off real prints.
- **Latency ladders.** `crypto_ladder` and `niche_ladder` each run five arms in one
  process (`v2_<kind>_<ms>ms`, 0/125/250/375/500ms), re-quoting every 0.1s (crypto)
  or 0.5s (niche). Arms in one process that differ in anything else are refused at
  startup. The niche ladder measures nothing and the crypto rungs are mislabelled
  (Future work 6).
- **Skew tilts** are `ArmConfig.book_tilt` and `spot_tilt` (a multiple of the base
  setting, 0 = off). The spot tilt's coefficient is `SPOT_BETA_BPS` in
  `v2/fairvalue.py` (BTC 0.30, ETH 0.60), set once from
  `polymarket-btc-options/research/skew_eval.py`. `v2_crypto` reached its loss
  limit (-$194) and is reduce-only, hence `v2_crypto_ref`.
- **Scoring** (`scripts/ab_report.py`): per-arm PnL net of fees; exits by path
  (passive / crossed / settled); realized cents per resolved contract; 5m/60m
  markouts from Kalshi candles; a paired comparison per session with bootstrap
  intervals, `p_value`, `mde`, `sessions_to_detect` and `multiple_comparisons`;
  `latency_curve`; `skew_markouts` (60s markout by whether the book leaned with the
  fill); per v2 arm `decomposition` (`spread`, `adverse` to 60s, `carry`,
  `unattributed`, summing to `pnl`), `inventory` and `fill_stats`; per arm
  `restated` (P&L from fill cash flows plus open positions at the report's marks)
  and a top-level `restated` with the comparisons recomputed. No published field
  reads from `restated`. The report exits 1 before touching `daily.jsonl` if an
  arm's `portfolio.json` is missing or unreadable.
- **Kill criteria, fixed before the first fill:** no verdict before 14 paired days;
  a treatment with negative realized expectancy per resolved contract after 200
  contracts is stopped; any exposure breach stops the arm until fixed.
- **Schedule.** `com.amar.pmm_paper_session` fires every 10 minutes;
  `scripts/session.py` runs the arms for 6 awake hours a day (`SESSION_HOURS`) via
  `scripts/paper_launch.py`, logs in `logs/paper_<arm>.log`. When the budget is
  spent `run_report.sh` scores, validates and pushes. A sleep is a disconnect: v2
  (`Engine._on_wake`) voids resting paper orders and re-snapshots; v1 saves its
  portfolio and exits, and the controller restarts it.
- **State.** `research/data/ab/<arm>/` (`portfolio.json`, `fills.jsonl`,
  `settlements.jsonl`, `status.json`), `research/data/ab/daily.jsonl`,
  `research/data/ab/tape_{crypto,niche}.jsonl`.
- **Phases.** Phase 1 (2026-09-25..10-29, no aggro close) and phase 2
  (2026-10-30..11-02, aggro close at all times, stopped on its kill criteria) are
  in `archive/`. Arms change only between phases.

## Results

**v1, April 2026 paper sessions** (no fees charged, so optimistic).

| session | start capital | fills | net PnL |
|---|---:|---:|---:|
| overnight (toy) | $100 | 10 | -$0.03 |
| sunday_day | $1,000 | 314 | -$8.10 |
| sunday_night | $10,000 | 315 | -$24.15 |
| monday_1c_test | $10,000 | 575 | +$0.17 |
| monday_night_3c | $3,880 | 743 | -$12.26 |
| tuesday | $3,880 | 538 | -$22.48 |
| wed | $3,880 | 875 | -$33.21 |
| final (Apr 22-23) | $3,880 | 1,008 | -$30.80 |

Final session's round trips by the fill that closed them:

| closing fill | n | total | mean |
|---|---:|---:|---:|
| FORCE_CLOSE (30-min timer) | 404 | -$25.21 | -6.2c |
| AGG_CLOSE | 35 | -$7.49 | -21.4c |
| paper-flatten | 7 | -$0.32 | -4.6c |
| passive | 32 | +$1.55 | +4.8c |

Verdict: only passive exits made money and only 32 of ~478 closes were passive.
Both forced exits are off by default; v2 has none. Causes found in the v1 quoter:
the inside-the-TOB clip discards `min_spread_cents` (a 1c spread on a 3c book),
inverts on a 1c book, and under inventory clips bid and ask onto the same cent so
the quote is dropped. `research/restate.py` reproduces the table from the April
record (Wed -$33.21: crossed -$34.72, passive +$0.83).

**Phase 3 P&L, reported against restated** (to 2026-12-26; `research/restate.py`;
cause in Future work 1).

| arm | reported | restated |
|---|---|---|
| `v2_crypto` | -$194.71 | -$346.66 |
| `v2_niche` | -$132.99 | -$190.17 |
| niche rungs | -$126.28 | -$195.66 |
| crypto rungs | | $116 to $159 worse each |
| `baseline` | unchanged | |
| skew arms and `v2_crypto_ref` | | $0.15 worse to $2.65 better |

Per day against v1 (n=45 days, bootstrap interval; Bonferroni alpha 0.0083):

| arm | reported | p | restated | p | verdict |
|---|---|---|---|---|---|
| `v2_niche` | -$1.68 [-3.57, +0.10] | 0.066 | -$2.82 [-4.84, -0.75] | 0.006 | worse than v1 only when restated |
| `v2_crypto` | -$3.57 [-6.79, -0.24] | 0.033 | -$6.95 [-11.23, -2.74] | 0.001 | worse than v1; survives Bonferroni only restated |

The skew comparisons have two days each; their restated p-values are not evidence.

**Decomposition** (2026-12-25, phase 3 to date, 60s horizon).

| arm | spread | adverse | carry | unsplit fills | fills sum | reported |
|---|---|---|---|---|---|---|
| `v2_niche` | +$433.24 | -$317.33 | -$277.39 | 265, -$22.25 | -$184.01 (fees -$0.29) | -$128.09 (ledger gap +$55.92) |
| `v2_crypto` | -$46.38 | -$365.22 | +$87.04 | 524, -$22.11 | -$346.66 | -$194.71 |

Niche adverse selection per contract grows with the horizon: -1.53c at 10s, -1.88c
at 60s, -2.31c at 300s, -2.80c at 3600s (n = 12,311 to 5,586 fills); it is flat 23%
of a market's life and at its 5-contract limit 5%. Crypto's median fill is 2.5s
after placing, at or through the mid it records. Verdict: niche earns its spread
and gives back more holding; crypto has no spread to give.

By tactic and quote age (`research/fill_decomp.py`, 2026-12-27, cents a contract,
60s adverse, 95% CI clustered by day; crypto 37 days, niche 52):

| arm, group | contracts | spread | adverse |
|---|---|---|---|
| crypto improve | 2,600 | +0.05 [-0.26, +0.35] | -0.97 [-2.06, +0.13] |
| crypto join | 13,700 | -0.24 [-0.30, -0.19] | -0.93 [-1.26, -0.60] |
| crypto rest | 14,606 | -0.10 [-0.18, -0.02] | -1.46 [-1.81, -1.11] |
| crypto age <1s | 5,440 | -0.64 [-0.75, -0.53] | -1.51 [-2.27, -0.75] |
| crypto age 10-30s | 4,120 | +0.22 [+0.14, +0.30] | -0.95 [-1.23, -0.66] |
| niche improve | 7,342 | +4.49 [+4.11, +4.87] | -2.15 [-2.43, -1.87] |
| niche join | 2,453 | +1.07 [+0.88, +1.26] | -1.18 [-1.50, -0.87] |
| niche rest | 7,686 | +1.15 [+0.98, +1.31] | -1.79 [-2.13, -1.45] |
| niche age 1-3s | 590 | +1.45 [+1.03, +1.87] | -2.47 [-3.32, -1.62] |
| niche age 100s+ | 3,693 | +3.70 [+3.23, +4.18] | -1.40 [-1.64, -1.16] |

Verdict: younger quotes are filled worse on both legs in both arms.

**Order placement, first run** (`research/queue_study.py`, 2026-12-25, two
sessions, 9.9h of tape). Too thin to act on.

| measure | crypto | niche |
|---|---|---|
| touch join filled within 300s, shortest vs longest queue quartile | 65% vs 27% (n=1,150 each) | 45% vs 16% (n=889 each) |
| 60s markout, most vs least size behind the fill | +0.62c [-0.22, +1.47] vs -2.26c [-3.24, -1.29] (`v2_crypto_ref`, n=221 each) | nothing (65 fills a bucket) |
| level kept half its size 60s later, 3x-median wall vs other levels | 47% vs 84% | 69% vs 81% |

**Power** (2026-12-24): 2 tests; `v2_crypto` vs baseline nominal at p=0.03, none
survive Bonferroni; `v2_niche` needs about 60 sessions to resolve. The skew arms'
comparisons are still collecting.

Decision records:

- 1-of-N player props are not two-sided MM territory (golf, 2026-04-19, -$8.45).
- Correlated strike ladders on a trending underlying lose the same way
  (comm_energy, -$13.34); commodities were dropped. v1 treats every market as
  independent.
- Simultaneous-resolve markets (`KX*MENTION`) are blacklisted by ticker pattern.
- Forcing an exit to control hold time turns adverse selection into a guaranteed
  spread payment (the close-path table above).
- Quote roughly inside [0.15, 0.85]: outside it tick size dominates.

## Data sources

Free and in use: Kalshi REST and websocket (key in `~/.config/prediction-mm/`),
Binance mirror for the crypto strikes. Free, not yet used: Kalshi `/historical/*`
candles and trades (keyless), NWS `api.weather.gov`, NOAA NBM/HRRR/GFS and ECMWF
open data, BLS v1, Deribit DVOL. Free, needs signup: FRED, BEA, BLS v2.

Paid, switched off (checked 2026-12-24):

| source | what it adds | cost | how to enable |
|---|---|---|---|
| The Odds API | sports fair values | $30-249 a month | not built; fair value in `src/pmm/v2/fairvalue.py` |
| Predexon | Kalshi book history | $49-249 a month | not built; loader in `research/` |
| Tardis.dev | book history, no Kalshi | price unverified | not built; loader in `research/` |
| Block Scholes | implied vol for the crypto strikes | GBP 499 a month | not built; sigma in `src/pmm/v2/fairvalue.py` |

Kalshi's fee schedule page could not be read (HTTP 429), so the maker-fee figures
in `trader/fees.py` are unverified against it.

## Future work

Each item: what / why / how / done when.

1. **Owner's call: reported P&L is wrong for every v2 arm; fix and restate, or
   caveat.** Evidence: the restated tables above. Why:
   `MarketPosition.add_fill` (`src/pmm/trader/position.py:82`) sets
   `avg_cost_dollars = price` whenever a closing fill leaves a position open, not
   only on a flip, so a partial close moves the remaining cost to the exit price
   and that gain or loss is never realized. The engine's loss limit reads the same
   number. How, at a phase boundary: replace the body of `add_fill` with
   `FixedPosition.add_fill` from `tests/test_restatement.py` (partial close keeps
   the cost basis, flip resets it, full close zeroes it; equal to cash flows on 200
   random sequences) and delete `test_KNOWN_BUG_partial_close_*`. Decide whether
   `pnl`, `daily.jsonl` and the site switch to the restated series for phase 3 or
   carry a caveat, and whether arms already at their loss limit are reset
   (`v2_crypto`; `v2_crypto_375ms` has not moved from -$197.07): a saved
   `realized_pnl` stays as the old code wrote it. Done when `ledger_gap` is 0.00
   for every arm, or the caveat is published.
2. **Owner's call: record when each daily row was taken** (adds a field or file
   beside `daily.jsonl`). Why: the restated series assigns fills to days from the
   report start times in `logs/report.log`, nine hours back from UTC; a rotated or
   missing log puts the whole gap in the newest row. Evidence: 2026-11-14 has a
   row and no `report start` line (the next is 2026-11-15T09:32Z), so its fills
   count from 11-15 and a hard check would stop the nightly report. How: a
   checked-in map of known gaps (day -> cutoff, 2026-11-14 the only entry) that
   `report_cutoffs` merges before raising on any other row date without a report,
   or have `build` write the snapshot's UTC time beside `daily.jsonl` and cut on
   it. Done when a row date without a cutoff raises, with a test, and the payload
   on a data copy is unchanged.
3. **Order placement.** What: decide where a quote should rest. Why: the first
   run (above) shows queue and support gradients on two sessions. How: rerun
   `research/queue_study.py` after a week of sessions (about 40h of tape); then two
   paper arms (an edge discount for size resting behind our price; never step in
   front of nothing) and a utility-scored ladder: per level, fill probability x
   (edge - expected markout), with a switching cost for forfeited queue. Reading:
   Moallemi & Yuan, Huang-Lehalle-Rosenbaum, Cont-Stoikov-Talreja. Done when every
   row has n >= 100, the size-behind gradient holds per session, and the fill
   table is checked against real orders (item 4).
4. **Owner's call: order log for the study** (changes the recorder, so only
   between phases). Why: the fill table in item 3 is a counterfactual under the
   paper venue's rule; unfilled orders are not recorded and the book is seen only
   when something prints. How: `v2/engine.py` appends each order's placement
   (ticker, side, price, queue ahead when live) and end (filled, cancelled) to
   `<arm>/orders.jsonl`, and a book snapshot on a timer to the tape. Done when
   `queue_study.py` table 1 runs on real orders and matches the counterfactual or
   replaces it.
5. **Choose the phase-4 change from the decomposition.** Why: niche loses on
   adverse and carry, crypto on adverse with no spread (tables above). How:
   nothing to build. Done when the phase-4 rule cites the term it is meant to move.
6. **Owner's call: the niche latency ladder measures nothing** (the fix is in the
   paper venue, so only between phases). Evidence: the five `v2_niche_*ms` rungs
   hold the same 12,712 fills, equal in time, ticker, side, price and size
   (2026-12-26). Why: `PaperVenue` acts on `ack_s` / `cancel_s` only inside
   `advance` (`venue.py:91`, `95-101`; `on_print` skips orders without a queue
   position, `venue.py:109`), which the engine calls once per step
   (`engine.py:398`, sleep at `409`), so every latency up to `step_s` lands at the
   next step. Niche steps at 0.5s, so 0 to 500ms are one arm; crypto steps at
   0.1s, so its rungs are really 100, 200, 300, 400 and 500ms (shortest fill age
   0.105s on the 0ms rung, 0.514s on the 500ms rung). How: in `on_print`, take the
   queue position from the book at the print for any order with `pr.t >= live_t`
   and none yet, and skip orders with `cancel_t <= pr.t`; or step the niche ladder
   at 0.1s and relabel the rungs. Done when two niche rungs differ in fills, or the
   ladder is retired.
7. **Skew: re-fit and power.** How: after a week of sessions re-fit the Binance
   imbalance slope from the recorded skew; change `SPOT_BETA_BPS` only between
   phases and only if the out-of-sample fit at the target horizon beats the value
   in use. After five scored sessions read `sessions_to_detect`; if it exceeds ~60
   for every skew arm, widen the tilt ladder. Done when each skew arm has a number
   or a decision.
8. **Report depth** (`scripts/ab_report.py`, `flow()`). Not reported: the tactic
   and age split in the payload (add it with a payload diff on a data copy);
   `quote_uptime` (`status.json` gates count ticks, with no history); time at the
   arm-level limits (dollar delta per underlying, gross contracts per event;
   `inventory.time_at_limit` covers only `q_max`). Nothing for `baseline`: v1
   writes no mid at fill, markout or position path. `spread` is against the mid
   read after the print, so it includes the print's own impact. Done when the
   payload carries the per-tactic table with n per arm.
9. **Website brief.** The payload carries fields the page and `check_paper_ab`
   ignore: `restated` (after item 1's decision), `fees`, `unsplit`,
   `unsplit_fills`, `ledger_gap`, `adverse_by_horizon`, and `p_value`, `mde`,
   `sessions_to_detect`, `multiple_comparisons`. How: in `feed.js`
   `decompositionPanel` print the ledger gap beside "unattributed" while item 1 is
   open; render the power figures beside the comparison rows; add typed checks.
   Done when the page shows one P&L series and says which, does not present an
   accounting difference as trading P&L, and states how many sessions each open
   comparison still needs.
10. **Owner's calls: robustness in files the session runs.** `run_report.sh` ends
    in `exit 0`, so `session.py` logs "publish <day>: exit 0" and marks the day
    published when the report failed (it does notify and skip the publish);
    `load_portfolio` (`trader/position.py`) turns an unreadable file into an empty
    book, which would restart an arm flat; `save_portfolio` writes in place, not by
    temp file and rename; the REST calls in `kalshi/client.py` are not checked for
    timeouts and bounded retries. Also profile the report: `--no-markouts` took
    3m11s of CPU on 240 MB on 2026-12-25, and `score_arm` replays every fill of
    every arm on each run. Done when each guard has a test.
11. **Owner's call: cleanup, second half.** Outside the import closure of what
    runs (`session.py` -> `paper_launch.py` -> `run_v2.py`, `run_report.sh` ->
    `ab_report.py`, tests) but named by a doc as operator tools:
    `scripts/{test_auth,sector_scan,fast_scan,collect_snapshots,list_markets,status_tick,pnl_tracker,fee_report,quoter_counterfactual,generate_subsector_docs,run_trader}.py`,
    `src/pmm/collector/`, `src/pmm/storage/`, `trader/runner.py` (the baseline
    runs the worktree's copy). `trader/{executor,quoter,risk}.py` are reached only
    by tests. `MORNING.md` still names the deleted `overnight_runner`. Also decide
    whether v1, with its `test_KNOWN_BUG_*` defects, stays on `main` once phase 3
    ends. How: decide per tool; delete it with its lines in this README,
    `docs/trader_guide.md` and `MORNING.md`. Done when every remaining script is
    reached by the session or named in "Run".
12. **Not measured** (free data, sources above): forecast-vs-market calibration per
    series; adverse selection around scheduled releases; whether Kalshi's Liquidity
    Incentive Program (per-market daily rewards for resting size; scheduled to end
    2027-01-01) changes the maker economics; fee drag per arm; correlation between
    related contracts (adjacent strikes, headline vs core), which v1 never used.
    Each is done when it prints a table with n, a baseline and an interval.
