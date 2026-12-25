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
day-over-day comparison with bootstrap intervals. On the April record it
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

Each item: what, why, how, done when. The 2026-12-24 pass removed dead code only (item 3);
report depth (item 4) was drafted and reverted unverified; robustness (item 5) was not started.

1. **Order placement, agreed plan.** (1) Done: book + tape recorder
   (`research/data/ab/tape_{crypto,niche}.jsonl`, every print with five levels a side). (2) After
   about a week of data, an offline study under `research/`: fill probability by queue ahead,
   markout by size resting behind a price, and wall persistence; read first Moallemi & Yuan (value
   of queue position), Huang-Lehalle-Rosenbaum (queue-reactive model), Cont-Stoikov-Talreja. Done
   when each has a table with n and a CI. (3) Two paper arms: support credit (edge discount for
   size resting behind our price), and never step in front of nothing. (4) Utility-scored ladder:
   per level, utility = fill probability x (edge - expected post-fill markout); best level per band
   per side, a switching cost for forfeited queue, joint scoring of levels, size by support. Arms
   change only between phases.
2. **Re-fit the skew coefficients.** After a week of sessions, re-fit the Binance imbalance slope
   from the recorded skew before changing `SPOT_BETA_BPS` (BTC 0.30, ETH 0.60); change it only
   between phases, and only if the out-of-sample fit at the target horizon beats the current value.
3. **Cleanup, second half (owner's call).** Removed on 2026-12-24, reached by no plist, session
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
4. **Report depth, written but not verified** (offline, `scripts/ab_report.py`). Per v2 arm from
   `fills.jsonl`: `decomposition` {horizon_s 60, spread = size x side x (mid_c - price_c), adverse =
   size x (60s markout) - spread, carry = pnl + fees - spread - adverse, fees, unattributed_fills}
   and `inventory` {mean_abs time-weighted per market from first fill to close (`t` +
   `hours_to_close`), max_abs, markets, time_at_limit}. Not computable from what is recorded: any
   of it for `baseline` (v1 writes no mid at fill, markout or position path), and time at limit
   (the limits are a dollar delta per underlying and gross contracts per event; a fill row has
   neither, nor the quoting mode; `events.jsonl` may). The 2026-12-24 draft passed two
   hand-computed tests but was reverted: the report takes over five minutes on the full data, so
   the run proving the old fields unchanged and the validator pass did not finish. *How:* rebuild
   from that description, run old and new on a copy of `research/data/ab` one at a time, diff,
   then `validate_predictions.py kalshi_mm_paper`. Still to add: fill age and tactic mix, quote
   uptime. *Done when:* old fields identical, new ones validate, a test per figure.
5. **Robustness not reviewed.** Check that `ab_report.py` refuses to write on empty or short data
   and replaces its output atomically, that `run_report.sh` exits non-zero on failure, and that
   every REST call in `kalshi/client.py` has a timeout and bounded retries. Add a test per guard. Also profile `ab_report.py --no-markouts`:
   it ran over seven minutes on 166 MB of arm data on 2026-12-24, and `score_arm` replays every
   fill of every arm on each run.
6. **Professional-desk questions, not yet measured.** Free data: Kalshi REST market data and
   `/historical/*` candles and trades (keyless), NWS `api.weather.gov` and NOAA NBM/HRRR/GFS and
   ECMWF open data for the weather series, BLS v1 for releases, Deribit DVOL and the Binance mirror
   for the crypto strikes. Questions: forecast-vs-market calibration per series; adverse selection
   around scheduled releases; whether Kalshi's Liquidity Incentive Program (per-market daily
   rewards for resting size; scheduled to end 2027-01-01) changes the maker economics; fee drag per
   arm. Free, needs signup: FRED, BEA, BLS v2. Paid, off (checked 2026-12-24): The Odds API $30-249
   a month for sports fair values; Predexon $49-249 a month or Tardis.dev (no Kalshi) for book
   history; Block Scholes GBP 499 a month for implied vol; Kalshi's fee schedule page could not be
   read (HTTP 429), so the maker-fee figures in `trader/fees.py` are unverified against it.
7. **Owner's call.** The three `test_KNOWN_BUG_*` quoter defects are in v1, which is frozen as the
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
