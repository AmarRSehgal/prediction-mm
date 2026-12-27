# prediction-mm

A Kalshi market-making bot built around an Avellaneda-Stoikov reservation
price, plus the research that picks which of Kalshi's ~13,700 series are worth
quoting at all.

## Status (2026-08-31; A/B below since 2026-09-25)

**Paper only. Not profitable. Do not go live.**

Eight paper sessions ran 2026-04-19 through 2026-04-23. Every session but one
lost money, and the sessions were consistent enough that the losses are
structural rather than variance:

| session | start capital | fills | net PnL |
|---|---:|---:|---:|
| overnight (toy) | $100 | 10 | -$0.03 |
| sunday_day | $1,000 | 314 | -$8.10 |
| sunday_night | $10,000 | 315 | -$24.15 |
| monday_1c_test | $10,000 | 575 | **+$0.17** |
| monday_night_3c | $3,880 | 743 | -$12.26 |
| tuesday | $3,880 | 538 | -$22.48 |
| wed | $3,880 | 875 | -$33.21 |
| final (Apr 22-23) | $3,880 | 1,008 | -$30.80 |

Roughly **-$130 across ~4,400 paper fills**. Nothing has run since 2026-04-23.

### What the loss actually is

Breaking the final session's round trips down by the fill that *closed* them:

| closing fill | n | total | mean |
|---|---:|---:|---:|
| FORCE_CLOSE (rule C, 30-min timer) | 404 | -$25.21 | -6.2c |
| AGG_CLOSE (aggressive close) | 35 | -$7.49 | -21.4c |
| paper-flatten | 7 | -$0.32 | -4.6c |
| **passive (a quote actually got hit)** | **32** | **+$1.55** | **+4.8c** |

Passive round trips - the actual market-making business - were the only
profitable exit path, in this and both other sessions that ran that code. Every
other path crosses the spread. Both forced-exit mechanisms are now disabled by
default.

That leaves the real problem: only 32 of ~478 closes were passive. The quoter
has three defects that explain why (all pinned by `test_KNOWN_BUG_*` tests):

1. **`min_spread_cents` is not enforced on the posted quote.** The AS spread
   respects it and then the inside-the-TOB clip discards it. On a 3c book the
   bot posts a 1c spread - at most 1c of gross capture against multi-cent
   adverse selection.
2. **On a 1c book the clip inverts** and the bot joins both sides of the TOB
   for zero gross edge.
3. **Real inventory silences the quoter instead of skewing it.** The skewed
   reservation price gets clipped back until bid and ask land on the same cent
   and the quote is dropped - so a position can only be exited by crossing.
   This is what made the forced-exit mechanisms look necessary.

There is also **no fee model anywhere in the repo**. Kalshi's fee is material
relative to a 1-3c capture, so every PnL number above is optimistic.

## Paper A/B: v1 against v2 (running since 2026-09-25; phase 3 since 2026-11-04)

**Phase 3 from 2026-11-04.** Restarted from flat on a new machine; its first session (2026-11-03, on the old machine) was discarded, not scored. Every v2 arm, ladders included, quotes normally, goes reduce-only once its position could not be unwound in time (5x the time to trade it at 10% of volume), and rests what is left at the touch to close only in a final window. Phase 1 (2026-09-25..10-29, no aggro close) and phase 2 (2026-10-30..11-02, aggro close at all times, stopped on its kill criteria) are archived with their raw records and final reports in `archive/`; each README says what happened and how to re-score it. Each report gives every maker arm's break-even maker rebate in bps of notional.


The quoter fixes and fee model above were scored only against the recorded
April tape. To find out whether the code is actually better, three arms now run
side by side in paper, on the same days:

| arm | code | universe | fair value |
|---|---|---|---|
| `baseline` | v1, frozen at tag `paper-ab-baseline`, run from `.worktrees/baseline` | `TARGET_SUBSECTORS` | touch mid (AS) |
| `v2_niche` | `src/pmm/v2/` | the same | depth-weighted Kalshi mid |
| `v2_crypto` | `src/pmm/v2/` | KXBTCD / KXETHD hourly strikes | Binance binary model anchored to the Kalshi book |

What v2 changes, each aimed at a measured v1 loss:

- **Never crosses the spread.** No flatten, no forced close. An edge curve in
  cents skews both quotes against inventory until the reducing side quotes
  through fair value; anything not quoted out is held to resolution and settled
  at 0/100 off Kalshi's own `result`. Game windows, blackouts and the calendar
  switch a market to reduce-only instead of flattening it.
- **Edge, not a fixed min spread**: base + volatility + days-to-resolution
  (capital lockup) + skew. A 1c book sits out at flat inventory by construction.
- **Pushed data.** Books and trades come off the Kalshi websocket; REST is only
  universe discovery and settlement.
- **Correlated exposure**: crypto nets $-delta across every strike of an
  underlying; niche caps gross contracts per event.
- **Stricter paper venue** (`v2/venue.py`): queue behind the size at its own
  price, 0.5s ack/cancel latency, whole-contract fills off real prints. This
  biases the comparison *against* v2.

**Latency ladder (since 2026-09-28).** `crypto_ladder` and `niche_ladder` each run one
process with five arms (`v2_<kind>_<ms>ms`, 0/125/250/375/500ms paper order latency)
sharing one feed, universe and fair value, re-quoting on a faster step (0.1s crypto,
0.5s niche) so the rungs differ only in latency. Arms in one process that differ in
anything else are refused at startup. The report's `latency_curve` gives PnL, realized
per resolved contract, passive vs settled per contract, and the 60s live markout per rung.

Scoring is `scripts/ab_report.py`: per-arm PnL net of fees, exits split by path
(passive / crossed / settled), realized cents per resolved contract, 5m/60m
markouts from Kalshi candles computed identically for every arm, and a paired
day-over-day comparison with bootstrap intervals. Each v2 arm also carries a
`decomposition` of its P&L in dollars from its own fill rows (spread against the
mid recorded with each fill, adverse selection to the 60s markout, carry from
there to settlement or the last mark, and `unattributed`: fees, the fills that
have no mid or markout, and `ledger_gap`; the four sum to `pnl`), an `inventory`
block (time-weighted mean and max absolute position per market against the
per-market limit, share of time at the limit and flat, contracts traded per
contract-hour held) and `fill_stats` (median resting age). Every arm carries a
`restated` block, the same P&L from its fills' cash flows plus open positions at
the report's marks (`pnl`, `ledger_gap`, `cumulative` per day, `pnl_per_unit` and
its interval), and the payload a top-level `restated` with the `comparisons` and
`multiple_comparisons` recomputed on it; no published field reads from either
(Future work 0). `research/restate.py` prints both side by side. On the April record it
reproduces this README's table exactly (Wed session -$33.21: crossed -$34.72,
passive +$0.83).

**Kill criteria, fixed before the first fill:** no verdict before 14 paired
days; a treatment with negative realized expectancy per resolved contract after
200 contracts is stopped; any exposure breach stops the arm until fixed.

Schedule: `com.amar.pmm_paper_session` fires every 10 minutes and
`scripts/session.py` runs all three arms together for 6 hours a day of **awake**
time (`SESSION_HOURS` overrides), counted on the monotonic clock, which stops
while the lid is closed. Arms run via `scripts/paper_launch.py` with rotating
logs in `logs/paper_<arm>.log`. When the budget is spent, `run_report.sh`
scores, validates and pushes `predictions/kalshi_mm_paper.json`; a "day" in the
comparison is one session.

Closing the laptop is handled as a disconnect with cancel-on-disconnect, never
as trading time: v2 (`Engine._on_wake`) voids its resting paper orders,
re-snapshots the books and restarts its anchors and vol; v1's code is not
touched, so `paper_launch.py` makes its first paper-venue or flatten call after
a sleep save the portfolio and exit, and the controller restarts it clean.
Positions are kept across the gap and anything that resolved meanwhile settles.

State: `research/data/ab/<arm>/` (`portfolio.json`, `fills.jsonl`,
`settlements.jsonl`, `status.json`) and `research/data/ab/daily.jsonl`.
Paper only: `pmm.v2` has no order path at all.

## Book skew (added 2026-12-24)

Does the shape of the order book say which way the next move leans? Two books are read:
the Kalshi market's own (imbalance and microprice over the best three levels a side,
`KalshiBook.skew`) and, for the crypto strikes, Binance's top 20 levels in the underlying
(`BinanceSpot.imb`). Imbalance is `(bids - asks) / (bids + asks)`; the microprice is the
mid pulled toward the thinner side.

Four arms, each one change to an existing v2 arm, running in that arm's process on the
same feed and compared with it over the days both ran:

| arm | change | in |
|---|---|---|
| `v2_niche_micro` | fair value moves by microprice minus mid | `v2_niche` |
| `v2_crypto_ref` | nothing: `v2_crypto` restarted flat, as the control | |
| `v2_crypto_bookskew` | the same Kalshi-book tilt | `v2_crypto_ref` |
| `v2_crypto_spotskew` | priced at the spot Binance's book leans toward | `v2_crypto_ref` |
| `v2_crypto_skew` | both | `v2_crypto_ref` |

`v2_crypto` itself reached its pre-set loss limit (-$194) and is reduce-only, so it cannot
be the control; `v2_crypto_ref` is the same arm started flat with the skew arms.

Each tilt is a sensitivity on `ArmConfig` (`book_tilt`, `spot_tilt`: a multiple of the base
setting, 0 = off), so a rung at half or double is one `replace(...)` away. Kalshi fills are
too sparse to run a ladder here; the Polymarket bot runs one. The Kalshi-book tilt has no fitted parameter. The spot tilt has one per symbol,
`SPOT_BETA_BPS` in `v2/fairvalue.py`, set once from a recording
(`polymarket-btc-options/research/skew_eval.py`) and then held.

Every v2 fill now records both imbalances, and the report publishes `skew_markouts`: the
60-second markout of every fill, split by whether the book leaned with the fill or
against it. That number exists for every arm, skew or not, and is the first thing to
read: if fills against the lean mark out worse, the tilt has something to work with.

## Layout

```
src/pmm/
  config.py                 env-driven config; key path, base URL, data dir
  kalshi/
    auth.py                 RSA-PSS request signing
    client.py               READ-ONLY REST client (no order methods, on purpose)
  analysis/
    taxonomy.py             ticker/title -> one of ~105 subsectors
  collector/snapshot.py     orderbook snapshot collection
  storage/parquet.py        parquet IO
  trader/
    runner.py               main loop: universe -> window -> quote -> risk -> execute
    quoter.py               AS reservation price + spread
    risk.py                 exposure / inventory caps, kill switch
    position.py             per-market inventory, realized/unrealized PnL
    executor.py             PaperExecutor (trade-match sim) + LiveExecutor
    universe.py             market discovery, price band, ticker blacklist
    schedule.py             game-window / TTE state machine
    subsector_tuning.py     per-subsector gamma, blackouts, gates
    events_calendar.py      known tournaments / earnings / macro releases
    config.py               target subsectors, risk limits, AS params
scripts/                    entry points (see below)
tests/                      unit tests (pytest)
docs/
  theory/                   MM fundamentals, orderbook reading, AS deep dive
  strategy/                 target markets, safe windows, correlation structure
  venues/                   Kalshi vs Polymarket vs Manifold
  subsectors/               auto-generated per-subsector stat sheets (~105)
  trader_guide.md           operational guide
```

## Running it

Use the real system python, not a work virtualenv:

```bash
cd ~/personal/prediction-mm
alias pmmpy='env -u PYTHONPATH /opt/local/bin/python3.13'

pmmpy scripts/test_auth.py              # read-only auth smoke test
pmmpy scripts/sector_scan.py            # full universe scan (~13.7k series, ~1h)
pmmpy scripts/fast_scan.py              # quicker series pull
pmmpy scripts/collect_snapshots.py      # orderbook snapshots
pmmpy scripts/run_trader.py --duration 3600   # PAPER, one hour
pmmpy scripts/status_tick.py            # one-shot status of the paper portfolio
pmmpy -m pytest tests/ -q               # unit tests
```

`scripts/pnl_tracker.py` is a daemon: it appends a row per minute forever and
never exits. Import `snapshot()` from it for a one-shot read instead.

### Live mode

`scripts/run_trader.py --live` places **real orders with real money**. It
requires the `--live` flag, a key with trade scope, and typing `GO` at a
prompt. `TraderConfig.dry_run` defaults to `True` and `LiveExecutor` is
unreachable without the flag.

Given the record above, live is not a sensible next step. Before it ever is:
the quoter defects need fixing, a fee model needs adding, and a session needs
to be positive on passive round trips alone.

Known live-mode bugs (paper mode is unaffected, but fix before live):
- `LiveExecutor.reconcile_fills` re-adds the same fill every cycle while an
  order is partially filled - there is no dedup on fill id.
- `TraderRunner.flatten_market` claims to cross the spread but prices off
  `mid +/- 2c` and ignores the `yes_bid`/`yes_ask` it is handed, so it can rest
  passively instead of flattening.
- The daily stop loss trips on realized PnL only and ignores mark-to-market.

## Thesis

1. **Target illiquid / inefficient markets** where informed flow is minimal.
   Avoid headline politics and anything with a public model.
2. **Be time-aware.** Every market has safe windows and dangerous ones
   (scheduled releases, live game play). Quote in the former, pull in the
   latter. This is `schedule.py` + `events_calendar.py` + per-subsector
   blackouts.
3. **Avoid extreme probabilities** (outside roughly [0.15, 0.85]): tick size
   dominates and resolution risk fat-tails.
4. **Derive risk parameters from data**, not theory defaults - hence
   `docs/subsectors/`.
5. **Exploit correlation structure** between related contracts (adjacent
   strikes, headline vs core, win vs vote-share). **Not built.** The bot treats
   every market as independent, which is exactly why commodities were dropped
   after a strike-ladder correlation loss. This is the largest unbuilt piece of
   the original thesis.

## Lessons paid for

- **1-of-N player props are not two-sided MM territory** (golf, 2026-04-19,
  -$8.45). ~30 players compete for N places; each "Top 20" binary looks
  independent and mean-reverting until the leaderboard settles and 70% go to
  1c while 30% go to 99c.
- **Correlated strike ladders on a trending underlying** lose the same way
  (comm_energy, -$13.34). Passive asks cannot chase a trend.
- **Simultaneous-resolve markets** (`KX*MENTION`) resolve every contract in the
  event at once; blacklisted by ticker pattern.
- **Forcing an exit to control hold time converts adverse selection into a
  guaranteed spread payment.** The cure was worse than the disease.

## Ground rules

- No API keys in the repo. Ever. `.gitignore` is strict; keys live in
  `~/.config/prediction-mm/`.
- Paper before live. Small before big.
- Never run with `--live` casually. The prompt exists for a reason.

## Future work

Each item: what, why, how, done when. The 2026-12-25 pass landed the report's `decomposition`,
`inventory` and `fill_stats` blocks and the first run of the order-placement study, and found
item 0.

0. **Reported P&L is wrong for every v2 arm (owner's call: fix and restate, or not).**
   `MarketPosition.add_fill` (`src/pmm/trader/position.py:82`) sets `avg_cost_dollars = price`
   whenever a closing fill leaves a position open, not only when it flips, so a partial close
   moves the rest of the position's cost to the exit price and the loss or gain on it is never
   realized. The engine's loss limit reads the same number. The restatement is built and
   published nowhere: the report's `restated` blocks (cash flows plus the same marks; the mark
   cancels out of the difference, so past days need no history of marks) and
   `research/restate.py`. Phase 3 to 2026-12-26, reported -> restated: `v2_crypto` -$194.71
   -> -$346.66, `v2_niche` -$132.99 -> -$190.17, crypto rungs $116 to $159 worse each, niche
   rungs -$126.28 -> -$195.66, `baseline` unchanged, the four skew arms and `v2_crypto_ref`
   $0.15 worse to $2.65 better. Per day against v1 (n=45 days): `v2_niche` -$1.68 [-3.57,
   +0.10], p=0.066, indistinguishable -> -$2.82 [-4.84, -0.75], p=0.006, worse; `v2_crypto`
   -$3.57 [-6.79, -0.24], p=0.033 -> -$6.95 [-11.23, -2.74], p=0.001, worse still. Neither
   survived Bonferroni (alpha 0.0083) as reported; both do restated. The skew comparisons have
   two days each: their restated p-values (bookskew and skew vs ref print 0.0) are two
   near-equal differences, not evidence. Days are assigned by the report times in
   `logs/report.log`; 2026-11-14 has none, so its fills count from 11-15. *How:* at a phase
   boundary replace the body of `add_fill` with `FixedPosition.add_fill` from
   `tests/test_restatement.py` (partial close keeps the cost basis, flip resets it, full
   close zeroes it; equal to cash flows on 200 random sequences) and delete
   `test_KNOWN_BUG_partial_close_*`; decide whether `pnl`, `daily.jsonl` and the site switch to
   the restated series for phase 3 or carry a caveat. A saved `realized_pnl` stays as the old code
   wrote it, so the arms already at their loss limit (`v2_crypto`; `v2_crypto_375ms` has not
   moved from -$197.07) need a decision on resetting too. *Done when:* `ledger_gap` is 0.00 for every arm, or the caveat is published.
1. **Order placement, agreed plan.** (1) Done: book + tape recorder
   (`research/data/ab/tape_{crypto,niche}.jsonl`, every print with five levels a side). (2)
   Scaffolded: `research/queue_study.py` prints fill probability by queue ahead, 60s markout by
   size resting behind the fill price, and wall persistence, each with n, a 95% interval and an
   all-rows baseline. First run, 2026-12-25, on two sessions (9.9h): too thin to act on. Touch
   joins filled within 300s 65% in the shortest-queue quartile against 27% in the longest
   (crypto, n=1,150 each) and 45% against 16% (niche, n=889 each); `v2_crypto_ref` fills with the
   most size behind marked out +0.62c [-0.22, +1.47] against -2.26c [-3.24, -1.29] with the
   least (n=221 each); niche has 65 fills a bucket and shows nothing; a level 3x its side's
   median kept half its size 60s later 47% of the time against 84% for other levels (crypto),
   69% against 81% (niche). *How:* rerun after a week of sessions (about 40h of tape); read
   first Moallemi & Yuan (value of queue position), Huang-Lehalle-Rosenbaum (queue-reactive
   model), Cont-Stoikov-Talreja. *Done when:* every row has n >= 100, the size-behind gradient
   holds per session, and the fill table is checked against real orders (item 2). (3) Two paper
   arms: support credit (edge discount for size resting behind our price), and never step in
   front of nothing. (4) Utility-scored ladder: per level, utility = fill probability x (edge -
   expected post-fill markout); best level per band per side, a switching cost for forfeited
   queue, joint scoring of levels, size by support. Arms change only between phases.
2. **Order log for the study (owner's call: it changes the recorder, so only between phases).**
   The fill table in item 1 is a counterfactual under the paper venue's rule, because nothing
   records the orders that did not fill, and the book is only seen when something prints, so
   quiet books are under-sampled. *How:* have `v2/engine.py` append each order's placement
   (ticker, side, price, queue ahead when it went live) and its end (filled, cancelled) to
   `<arm>/orders.jsonl`, and a book snapshot on a timer to the tape. *Done when:*
   `queue_study.py` table 1 runs on real orders and matches the counterfactual or replaces it.
3. **Re-fit the skew coefficients.** After a week of sessions, re-fit the Binance imbalance slope
   from the recorded skew before changing `SPOT_BETA_BPS` (BTC 0.30, ETH 0.60); change it only
   between phases, and only if the out-of-sample fit at the target horizon beats the current value.
4. **Read the decomposition before the next phase.** 2026-12-25, phase 3 to date, 60s horizon:
   `v2_niche` spread +$433.24, adverse -$317.33, carry -$277.39, 265 unsplit fills -$22.25,
   fees -$0.29 (fills sum to -$184.01; reported -$128.09 after a +$55.92 ledger gap, item 0);
   `v2_crypto` spread -$46.38, adverse -$365.22, carry +$87.04, 524 unsplit fills -$22.11
   (-$346.66; reported -$194.71). Niche earns its spread and gives back more holding (adverse
   selection grows with the horizon: -1.53c a contract at 10s, -1.88c at 60s, -2.31c at 300s,
   -2.80c at 3600s, n = 12,311 to 5,586 fills; flat 23% of a market's life, at its 5-contract
   limit 5%); crypto is filled at or through the mid it records (median fill 2.5s after
   placing), so it has no spread to give. *How:* nothing to build; choose the phase 4 change
   from these. *Done when:* the phase 4 rule cites the term it is meant to move.
   By tactic and quote age (`research/fill_decomp.py`, 2026-12-27, phase 3 to date, cents a
   contract, 60s adverse, 95% CI clustered by day; crypto 37 days, niche 52):

   | arm, group | contracts | spread | adverse |
   |---|---|---|---|
   | crypto improve / join / rest | 2,600 / 13,700 / 14,606 | +0.05 [-0.26, +0.35] / -0.24 [-0.30, -0.19] / -0.10 [-0.18, -0.02] | -0.97 [-2.06, +0.13] / -0.93 [-1.26, -0.60] / -1.46 [-1.81, -1.11] |
   | crypto age <1s / 10-30s | 5,440 / 4,120 | -0.64 [-0.75, -0.53] / +0.22 [+0.14, +0.30] | -1.51 [-2.27, -0.75] / -0.95 [-1.23, -0.66] |
   | niche improve / join / rest | 7,342 / 2,453 / 7,686 | +4.49 [+4.11, +4.87] / +1.07 [+0.88, +1.26] / +1.15 [+0.98, +1.31] | -2.15 [-2.43, -1.87] / -1.18 [-1.50, -0.87] / -1.79 [-2.13, -1.45] |
   | niche age 1-3s / 100s+ | 590 / 3,693 | +1.45 [+1.03, +1.87] / +3.70 [+3.23, +4.18] | -2.47 [-3.32, -1.62] / -1.40 [-1.64, -1.16] |

   Younger quotes are filled worse on both legs in both arms: crypto quotes under a second old
   are filled through the mid; niche `improve` earns the most spread and pays the most adverse.
5. **Report depth, the rest** (offline, `scripts/ab_report.py`, `flow()`). Not yet reported:
   the tactic and age split above in the payload (it changes the report, so add it with a
   payload diff on a data copy); `quote_uptime`, which the site can render but fill rows cannot give
   (`status.json` gates count ticks, with no history); time at the arm-level limits (dollar delta
   per underlying, gross contracts per event), where `inventory.time_at_limit` covers only the
   per-market cap `q_max`. Nothing for `baseline`: v1 writes no mid at fill, markout or position
   path. `spread` is against the mid stored with the fill, which the engine reads after the
   print, so it already includes the print's own impact. *Done when:* the payload carries the
   per-tactic table with n per arm.
   **The niche latency ladder measures nothing (owner's call: the fix is in the paper venue,
   so only between phases).** The five `v2_niche_*ms` rungs hold the same 12,712 fills, equal in
   time, ticker, side, price and size (2026-12-26). The setting does reach each rung's venue
   (`engine.py:108` -> `engine.py:140`, `PaperVenue(ack_s=, cancel_s=)`, `venue.py:67`), but
   the venue acts on it only inside `advance`, which the engine calls once per decision step
   (`engine.py:398`, then sleeps `step_s`, `engine.py:409`): an order can fill only once
   `advance` has given it a queue position (`venue.py:95-101`; `on_print` skips orders without
   one, `venue.py:109`), and a cancel lands only when `advance` deletes the order
   (`venue.py:91`), until which it still fills. Orders are placed after `advance` in the same
   step, so every latency up to `step_s` goes live, and every cancel lands, at the next step.
   The niche ladder steps at 0.5s, so 0 to 500ms are one arm; the crypto ladder steps at 0.1s,
   so its rungs are really 100, 200, 300, 400 and 500ms (shortest fill age 0.105s on the 0ms
   rung, 0.514s on the 500ms rung). *How:* in `on_print`, take the queue position from the book
   at the print for any order with `pr.t >= live_t` and none yet, and skip orders with
   `cancel_t <= pr.t`; or step the niche ladder at 0.1s and relabel the rungs. *Done when:*
   two niche rungs differ in fills, or the ladder is retired.
6. **Say what "unattributed" holds on the site** (website brief). The page's panel and
   `check_paper_ab` already take `decomposition` {horizon_s, spread, adverse, carry,
   unattributed}, `inventory` {mean_abs, limit, time_at_limit} and `fill_stats`; the payload
   also carries `fees`, `unsplit`, `unsplit_fills`, `ledger_gap` and `adverse_by_horizon`, which
   the page does not show. *How:* in `feed.js` `decompositionPanel`, print the ledger gap beside
   "unattributed" while item 0 is open. *Done when:* the page does not present an accounting
   difference as trading P&L.
7. **Cleanup, second half (owner's call).** Removed on 2026-12-24, reached by no plist, session
   script, report, test or doc: `scripts/{analyze_candidates,backfill_missing,comprehensive_analysis,
   subsector_depth_analysis}.py`, `scripts/overnight_runner.sh` (called a `.venv` that no longer
   exists) and `src/pmm/analysis/{depth_metrics,metrics,ranking,time_of_day}.py`. Still outside the
   import closure of what runs (`session.py` -> `paper_launch.py` -> `run_v2.py`, `run_report.sh` ->
   `ab_report.py`, tests) but kept because a doc names them as operator tools: `scripts/{test_auth,
   sector_scan,fast_scan,collect_snapshots,list_markets,status_tick,pnl_tracker,fee_report,
   quoter_counterfactual,generate_subsector_docs,run_trader}.py`, `src/pmm/collector/`,
   `src/pmm/storage/`, and `trader/runner.py` (the baseline arm runs the worktree's copy, not
   `main`'s). `trader/{executor,quoter,risk}.py` are reached only by tests; v2 needs
   `trader/{config,events_calendar,fees,position,schedule,subsector_tuning,universe}.py`. *How:*
   decide per tool whether it is still used; delete it with its README/`docs/trader_guide.md`/
   `MORNING.md` lines (MORNING.md still names `overnight_runner`). *Done when:* every remaining
   script is either reached by the session or named in "Running it".
8. **Robustness, the rest.** `ab_report.py` now refuses an arm whose `portfolio.json` is missing
   or unreadable (it exits 1 before touching `daily.jsonl`; it used to score the arm $0).
   Owner's calls, all in files the session runs: `run_report.sh` ends in `exit 0`, so
   `session.py` logs "publish <day>: exit 0" and marks the day published when the report
   failed (it does notify and skip the publish); `load_portfolio` (`trader/position.py`) still
   turns an unreadable file into an empty book for the live arms, which would restart an arm
   flat; `save_portfolio` writes in place, not by temp file and rename; the REST calls in
   `kalshi/client.py` are not checked for timeouts and bounded retries. Add a test per guard. Also profile the report: `--no-markouts` took 3m11s of CPU on 240 MB on
   2026-12-25, and `score_arm` replays every fill of every arm on each run.
9. **Professional-desk questions, not yet measured.** Free data: Kalshi REST market data and
   `/historical/*` candles and trades (keyless), NWS `api.weather.gov` and NOAA NBM/HRRR/GFS and
   ECMWF open data for the weather series, BLS v1 for releases, Deribit DVOL and the Binance mirror
   for the crypto strikes. Questions: forecast-vs-market calibration per series; adverse selection
   around scheduled releases; whether Kalshi's Liquidity Incentive Program (per-market daily
   rewards for resting size; scheduled to end 2027-01-01) changes the maker economics; fee drag per
   arm. Free, needs signup: FRED, BEA, BLS v2. Paid, off (checked 2026-12-24): The Odds API $30-249
   a month for sports fair values; Predexon $49-249 a month or Tardis.dev (no Kalshi) for book
   history; Block Scholes GBP 499 a month for implied vol; Kalshi's fee schedule page could not be
   read (HTTP 429), so the maker-fee figures in `trader/fees.py` are unverified against it.
10. **Owner's call.** The three `test_KNOWN_BUG_*` quoter defects are in v1, which is frozen as the
   baseline; decide whether v1 stays on `main` at all once phase 3 ends.

- **Show the power figures on the site.** The report now carries `p_value`, `mde` and
  `sessions_to_detect` per comparison and a `multiple_comparisons` block (2026-12-24:
  2 tests, v2_crypto vs baseline nominal at p=0.03, none survive Bonferroni; v2_niche
  needs about 60 sessions to resolve). *How:* render them in the website's paper A/B
  panel (`feed.js`, beside the comparison rows) and add a typed check in the site
  validator's `check_paper_ab`. *Done when:* the Kalshi page states how many sessions
  each open comparison still needs.
- **Power for the skew arms.** Their comparisons are still "collecting", so all three
  fields are null. *How:* nothing to build; re-read after five scored sessions and, if
  `sessions_to_detect` exceeds ~60 for every skew arm, widen the tilt ladder rather
  than wait. *Done when:* each skew arm has a number or a decision.
- **Record when each daily row was taken (owner's call: it adds a field to `daily.jsonl`).**
  The restated series assigns fills to days from the report start times in `logs/report.log`,
  nine hours back from UTC; a rotated or missing log puts the whole gap in the newest row, and
  a day with no logged report (2026-11-14) shares the next day's. Failing loudly on such a
  day was not built (2026-12-27): 2026-11-14 has a row and no `report start` line (the next
  logged report is 2026-11-15T09:32Z), so a hard check would stop tonight's report. *How:*
  either a small checked-in map of known gaps (day -> cutoff time, 2026-11-14 the only entry)
  that `report_cutoffs` merges before raising on any other row date without a report, or
  have `build` write the snapshot's UTC time beside `daily.jsonl` (not in its rows) and cut on
  it. *Done when:* a row date without a cutoff raises, with a test, and the payload on a data
  copy is unchanged.
- **Show the restatement on the site** (website brief, after the decision in item 0). The
  payload carries `arms[].restated` {pnl, ledger_gap, cumulative, pnl_per_unit,
  pnl_per_unit_ci} and `restated` {comparisons, multiple_comparisons}; the page and
  `check_paper_ab` ignore both. *Done when:* the page shows one series and says which.
