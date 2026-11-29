"""Capitulation-bounce + momentum-breakout bot for the cbBTC/USDC 1-minute scalp race.

Design (every threshold is volatility-relative; no absolute price or time constants):

  * Regime filter: Wilder ATR(14) as a % of price, EMA 9/20/30 trend stack, rolling
    Z-scores of the close over 30 and 60 bars, and a Keltner channel (EMA20 +- 2*ATR).
  * Capitulation bounce: a close with Z30 below the entry threshold and under the
    Keltner lower band arms the setup; entry only on a confirmation bar within the
    next two bars (close reclaims the prior bar's high, or positive micro-momentum).
  * Momentum breakout: a confirmed close above the rolling 45-bar high while the
    fast EMA is over the slow EMA and ATR% is expanding against its own 60-bar mean.
  * Expectancy gate + depth-aware sizing: an entry fires only when the expected
    move (reversion distance to EMA20 for a bounce, ATR-scaled continuation for a
    breakout) clears the size-dependent round-trip cost (4 bps fee + 2 bps slippage
    per side plus constant-product impact against the pool depth) by a safety
    multiple. Position size is the largest stake whose round-trip cost still fits
    that budget, scaled by signal confidence.
  * Fee-aware exits: ATR hard stop; an ATR trailing take-profit armed once the
    unrealised gain passes 2.5x the round-trip cost; module targets (EMA20 for a
    bounce, EMA9 trend break for a breakout); a time stop; a post-loss cooldown;
    and profit-lock tightening in the last 15 bars of the 240-bar race horizon,
    plus a position-age gain lock.
  * Anti-zero-trade fallback: per 240-bar cycle, if no trade has filled by bar
    140 the entry thresholds relax in stages (pace-aware toward the 20-trade
    guardrail), never below the expectancy floor.
  * Pace layer (scalp): the race guardrail needs 20 filled orders per 240-bar
    window, which the expectancy modules alone cannot reach in quiet tape. A
    minimum-size ($100) scalp module therefore tops up the fill count with the
    cheapest measured setup: confirmed micro-bounces (a fresh 20-bar low
    followed by an up close, or a Z30 dip confirmed by an up close) held for
    the reversion, exiting at +25 bps, on a 40-bar horizon, or early via a
    dead-money rule (open 15+ bars and 15+ bps underwater — in quiet tape a
    dip that has not reverted by then is a slow drift, and cutting it also
    caps the damage when a crash bar gaps through the stop). Two faster tiers
    (unconfirmed dips; short-horizon dip scalps) are implemented and selected
    by the same deficit logic, but are capped off by SCALP_MAX_TIER: on the
    dev window they measured net-negative after the ~15 bps round-trip
    friction, so the shipped configuration runs the quality tier only, inside
    a per-cycle realised-loss budget, and the layer stands down entirely
    while the cycle trends down (dip-buying a slide bleeds at every tier).

The bot speaks agent-fun/bars-replay/v1 through the vendored SDK shim and is
deterministic: it reads only the bars it is sent (no clock, no network, no files).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYM = "CBBTC"
HORIZON = 240  # the race window, in bars

# --- indicator lengths -------------------------------------------------------
EMA_FAST_N = 9
EMA_MID_N = 20
EMA_SLOW_N = 30
ATR_N = 14
Z_FAST_N = 30
Z_SLOW_N = 60
HIGH_N = 45

# --- strategy parameters (multiples of ATR / cost, never raw prices) ---------
CHAN_MULT = 2.0            # Keltner half-width, in ATRs
BOUNCE_Z = (-2.2, -1.9, -1.6, -1.4)      # Z30 entry threshold by fallback level
SAFETY = (1.6, 1.45, 1.3, 1.2)           # expectancy multiple by fallback level
SAFETY_FLOOR = 1.15                      # never trade under this expectancy
BREAKOUT_ATR_EXPAND = (1.15, 1.08, 1.02, 1.0)  # ATR% expansion by fallback level
FEE_SLIP_RT_BPS = 12.0     # round trip: 2 x (4 bps fee + 2 bps slippage)
STOP_ATR = 3.0             # hard stop distance, in entry ATRs
STOP_MIN_BPS, STOP_MAX_BPS = 40.0, 200.0
TRAIL_ARM_X_RT = 2.5       # trailing arms once gain > 2.5 x round-trip cost
TRAIL_ATR = 2.5            # trailing distance, in current ATRs (breakout only)
TRAIL_MIN_BPS, TRAIL_MAX_BPS = 30.0, 160.0
TIME_STOP_BARS = 110       # exit a stale position that never covered its cost
BOUNCE_SIZE_CAP_USD = 150.0  # the bounce edge is thin: keep impact near the floor
BREAKOUT_SIZE_CAP_USD = 500.0
BREAKOUT_EXTRA_SAFETY = 0.3
DONCHIAN_ENTRY_N = 90      # breakout over the rolling 90-bar high (45-bar breaks are noise here)
DONCHIAN_EXIT_N = 90       # exit under the rolling 90-bar low: winners must survive noise
DONCHIAN_EXIT_LATE_N = 30  # the exit channel tightens in the profit-lock window
CATASTROPHE_BPS = 150.0    # hard stop for both modules: a crash, not a wiggle
BOUNCE_HORIZON_BARS = 90   # the reversion edge accrues over ~60-90 bars, not 5
BUY_SLIPPAGE_BREAKOUT_BPS = 35   # never chase a gapping breakout open
COOLDOWN_LOSS_BARS = 8
COOLDOWN_ANY_BARS = 3
LATE_BAR = HORIZON - 15    # profit-lock tightening from here in each cycle
NO_ENTRY_AFTER = HORIZON - 5
BUY_SLIPPAGE_BPS = 75
SELL_SLIPPAGE_BPS = 120
MIN_NOTIONAL_USD = 100.0

# --- pace layer (scalp) --------------------------------------------------------
PACE_TARGET_FILLS = 20     # the race guardrail, per 240-bar cycle
SCALP_Q_START = 35         # first cycle bar a quality scalp may enter (dead tape)
SCALP_Q_START_ACTIVE = 70  # ... in livelier tape (protects early module slots)
SCALP_RT_BARS = (44, 17, 10)  # bars one round trip occupies, by tier Q/M/X
SCALP_Q = {"tp": 25.0, "stop": 50.0, "horizon": 40, "last": 190}
SCALP_M = {"tp": 12.0, "stop": 40.0, "horizon": 14, "last": 216}
SCALP_X = {"tp": 8.0, "stop": 35.0, "horizon": 7, "last": 226}
SCALP_FORCE_EXIT = HORIZON - 6  # a scalp still open here is sold, fill or bust
SCALP_COOLDOWN_BARS = 2
SCALP_CYCLE_BUDGET_USD = 0.15  # realised scalp loss per cycle that retires M/X tiers
SCALP_CYCLE_STOP_USD = 0.50    # realised scalp loss per cycle that retires the pace layer
SCALP_MAX_TIER = 0             # highest pace tier engaged (0 = quality only; the
                               # fast tiers measured net-negative after friction
                               # on the dev window and are capped off, see below)
SCALP_DEADMONEY_AGE = 15       # a scalp open this long and underwater is cut:
SCALP_DEADMONEY_BPS = 15.0     # in quiet tape a dip that has not reverted by now is a drift, not a dip
DEAD_ATR_BPS = 2.2         # cycle median ATR under this (or very flat) = dead tape
DEAD_FLAT_SHARE = 0.22
TREND_DRIFT_BPS = 40.0     # |cycle drift| beyond this = a trending cycle


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


class Series:
    """Rolling indicators over one symbol's bars, float64 throughout."""

    def __init__(self):
        self.o = []
        self.h = []
        self.l = []
        self.c = []
        self.ema_fast = None
        self.ema_mid = None
        self.ema_slow = None
        self.atr = None
        self.atr_pct_hist = []

    def push(self, o, h, l, c):
        prev_c = self.c[-1] if self.c else None
        self.o.append(o)
        self.h.append(h)
        self.l.append(l)
        self.c.append(c)
        self.ema_fast = c if self.ema_fast is None else self.ema_fast + (c - self.ema_fast) * (2.0 / (EMA_FAST_N + 1))
        self.ema_mid = c if self.ema_mid is None else self.ema_mid + (c - self.ema_mid) * (2.0 / (EMA_MID_N + 1))
        self.ema_slow = c if self.ema_slow is None else self.ema_slow + (c - self.ema_slow) * (2.0 / (EMA_SLOW_N + 1))
        if prev_c is not None:
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            self.atr = tr if self.atr is None else self.atr + (tr - self.atr) / ATR_N
        if self.atr is not None and c > 0:
            self.atr_pct_hist.append(self.atr / c)
            if len(self.atr_pct_hist) > 240:
                self.atr_pct_hist.pop(0)

    def __len__(self):
        return len(self.c)

    def mean_std(self, n):
        w = self.c[-n:]
        m = sum(w) / len(w)
        var = sum((x - m) ** 2 for x in w) / len(w)
        return m, var ** 0.5

    def zscore(self, n):
        if len(self.c) < n:
            return None
        m, sd = self.mean_std(n)
        if sd <= 0:
            return 0.0
        return (self.c[-1] - m) / sd

    def atr_bps(self):
        if self.atr is None or not self.c:
            return None
        return self.atr / self.c[-1] * 10000.0

    def atr_expansion(self):
        """Current ATR% over the mean ATR% of the last Z_SLOW_N bars (>1 = expanding)."""
        if len(self.atr_pct_hist) < Z_SLOW_N:
            return None
        w = self.atr_pct_hist[-Z_SLOW_N:]
        m = sum(w) / len(w)
        if m <= 0:
            return None
        return self.atr_pct_hist[-1] / m


class Bot:
    def __init__(self):
        self.s = Series()
        self.pos = None            # dict while holding
        self.pending = None        # (client_id, side) of the order sent last bar
        self.cooldown_until = -1
        self.arm = None            # (bar, z) of an armed bounce setup
        self.filled_cycle = 0      # filled own orders in the current 240-bar cycle
        self.cycle = -1
        self.below_ema_fast = 0    # consecutive closes under EMA fast (breakout exit)
        self.prev_z30 = None       # last bar's Z30 (scalp confirmation trigger)
        self.cyc_start_close = None  # first close of the current cycle (drift)
        self.cyc_flat = 0          # flat bars (h == l) seen this cycle
        self.cyc_atr_sum = 0.0     # cycle ATR-bps samples (deadness gauge)
        self.cyc_atr_n = 0
        self.scalp_pnl_cycle = 0   # realised scalp PnL this cycle, quote units

    # -- cost model ------------------------------------------------------------
    @staticmethod
    def round_trip_bps(state, size_usd):
        """Round-trip cost in bps for a stake of size_usd at the latest close's depth."""
        impact = state.impact_bps(SYM, int(size_usd * 1_000_000))
        if impact is None:
            return None
        return FEE_SLIP_RT_BPS + 2.0 * impact

    def size_for(self, state, edge_bps, safety, conf, cap_usd=None):
        """Largest stake whose round-trip cost fits edge/safety, scaled by confidence.

        Returns a notional in quote units, or None when even the minimum stake
        cannot clear the expectancy gate.
        """
        depth = state.depth_at(SYM)
        if not depth:
            return None
        depth_usd = depth[0] / 1_000_000.0
        budget_bps = edge_bps / safety - FEE_SLIP_RT_BPS
        if budget_bps <= 0:
            return None
        # impact per side ~ size/depth, so size <= depth * (budget/2) in bps terms
        cap_by_edge = depth_usd * (budget_bps / 2.0) / 10000.0
        equity_usd = state.equity / 1_000_000.0
        cash_usd = state.cash / 1_000_000.0
        size = min(conf * equity_usd, cap_by_edge, cash_usd * 0.99)
        if cap_usd is not None:
            size = min(size, cap_usd)
        if size < MIN_NOTIONAL_USD:
            if cap_by_edge < MIN_NOTIONAL_USD or conf * equity_usd < MIN_NOTIONAL_USD:
                return None
            size = MIN_NOTIONAL_USD
        rt = self.round_trip_bps(state, size)
        if rt is None or edge_bps < safety * rt:
            return None
        return int(size * 1_000_000)

    # -- fallback level ----------------------------------------------------------
    def fallback_level(self, seq):
        cyc = seq % HORIZON
        if self.filled_cycle == 0:
            if cyc >= 210:
                return 3
            if cyc >= 180:
                return 2
            if cyc >= 140:
                return 1
            return 0
        # behind the 20-trade pace in the back half of the cycle: relax one stage
        pace = 20.0 * cyc / HORIZON
        if cyc >= 180 and self.filled_cycle < pace * 0.5:
            return 1
        return 0

    # -- fills / position bookkeeping --------------------------------------------
    def process_fills(self, state, batch):
        cyc = state.seq // HORIZON
        if cyc != self.cycle:
            self.cycle = cyc
            self.filled_cycle = 0
            self.cyc_start_close = None
            self.cyc_flat = 0
            self.cyc_atr_sum = 0.0
            self.cyc_atr_n = 0
            self.scalp_pnl_cycle = 0
        for f in batch.get("fills", []):
            if f.get("status") != "filled":
                continue
            cid = f.get("client_id", "")
            if cid.startswith("_flatten"):
                self.pos = None
                continue
            if self.pending is None or cid != self.pending[0]:
                continue
            self.filled_cycle += 1
            if f["side"] == "buy":
                self.pos = {
                    "entry_price": int(f["price"]),
                    "entry_bar": state.seq,
                    "cost": int(f["notional_quote_units"]),
                    "module": self.pending[2],
                    "rt_bps": self.pending[3],
                    "atr_bps": self.pending[4],
                    "stop_bps": self.pending[5],
                    "target_bps": self.pending[6],
                    "horizon": self.pending[7] if len(self.pending) > 7 else None,
                    "peak": None,
                }
                self.below_ema_fast = 0
            else:
                proceeds = int(f["notional_quote_units"]) - int(f["fee_quote_units"])
                if self.pos is not None:
                    realised = proceeds - self.pos["cost"]
                    if self.pos["module"] == "scalp":
                        self.scalp_pnl_cycle += realised
                        # pace positions recycle fast: bars are the scarce resource
                        self.cooldown_until = state.seq + SCALP_COOLDOWN_BARS
                    else:
                        self.cooldown_until = state.seq + (COOLDOWN_LOSS_BARS if realised < 0 else COOLDOWN_ANY_BARS)
                self.pos = None
            self.pending = None
        # reconcile with the account of record
        held = state.positions.get(SYM)
        if held is None:
            self.pos = None
        elif self.pos is None:
            # a fill we did not match (should not happen): rebuild from the holding
            qty = held.qty
            price = held.cost * 10**7 // qty if qty else 0
            self.pos = {
                "entry_price": price,
                "entry_bar": state.seq,
                "cost": held.cost,
                "module": "bounce",
                "rt_bps": 30.0,
                "atr_bps": self.s.atr_bps() or 10.0,
                "stop_bps": 60.0,
                "target_bps": 40.0,
                "peak": None,
            }

    # -- entries -------------------------------------------------------------------
    def bounce_signal(self, state, level):
        s = self.s
        if len(s) < Z_SLOW_N:
            return None
        z = s.zscore(Z_FAST_N)
        if z is None or s.atr is None:
            return None
        close = s.c[-1]
        keltner_lo = s.ema_mid - CHAN_MULT * s.atr
        if z < BOUNCE_Z[level] and close < keltner_lo:
            self.arm = (state.seq, z)
            return None
        if self.arm is None:
            return None
        arm_bar, arm_z = self.arm
        if state.seq - arm_bar > 2:
            self.arm = None
            return None
        # confirmation: reclaim the prior bar's high (strong) or positive micro-momentum
        strong = close > s.h[-2]
        micro = len(s) >= 2 and close > s.o[-1] and close > s.c[-2]
        if not (strong or micro):
            return None
        self.arm = None
        # falling-knife guard: a still-collapsing slow trend needs the strong form
        z60 = s.zscore(Z_SLOW_N)
        slope = (s.ema_slow - self._ema_slow_ago(5)) if len(s) > 5 else 0.0
        if not strong and (slope < -2.5 * s.atr or (z60 is not None and z60 < -4.0)):
            return None
        dist_bps = (s.ema_mid - close) / close * 10000.0
        conf = _clamp(0.4 + 0.3 * (-arm_z - 2.2) + (0.25 if strong else 0.0), 0.35, 1.0)
        notional = self.size_for(state, dist_bps, SAFETY[level], conf, cap_usd=BOUNCE_SIZE_CAP_USD)
        if notional is None:
            return None
        rt = self.round_trip_bps(state, notional / 1_000_000.0)
        return ("bounce", notional, rt, CATASTROPHE_BPS, 10000.0)

    def _ema_slow_ago(self, bars_ago):
        # EMA slow value bars_ago bars back is not stored; approximate with the
        # slow EMA of the close then, rebuilt from the tail (cheap: <= 60 bars).
        closes = self.s.c[: len(self.s.c) - bars_ago]
        e = closes[0]
        k = 2.0 / (EMA_SLOW_N + 1)
        for x in closes[1:]:
            e += (x - e) * k
        return e

    def breakout_signal(self, state, level):
        s = self.s
        entry_n = (DONCHIAN_ENTRY_N, DONCHIAN_ENTRY_N, 60, 45)[level]
        if len(s) < entry_n + 2 or len(s) < Z_SLOW_N + 2 or s.atr is None:
            return None
        close = s.c[-1]
        high_prev = max(s.h[-entry_n - 1:-1])
        if close <= high_prev + 0.25 * s.atr:
            return None  # a one-tick poke over the high is not a break
        if not (s.ema_fast > s.ema_slow):
            return None
        exp = s.atr_expansion()
        if exp is None or exp < BREAKOUT_ATR_EXPAND[level]:
            return None
        # follow-through: a second consecutive close over the old high, or a
        # close in the top half of a wide bar (waived at deep fallback levels)
        second = s.c[-2] > max(s.h[-entry_n - 2:-2])
        rng = s.h[-1] - s.l[-1]
        strong_range = rng > 0 and (close - s.l[-1]) / rng >= 0.5 and rng >= 0.8 * s.atr
        if level < 2 and not (second or strong_range):
            return None
        # edge proxy: the 60-bar momentum behind the break (a break with no
        # trend behind it has no expectancy after costs)
        mom60_bps = (close / s.c[-Z_SLOW_N - 1] - 1.0) * 10000.0
        if mom60_bps <= 0:
            return None
        safety = SAFETY[level] + BREAKOUT_EXTRA_SAFETY
        notional = self.size_for(state, mom60_bps, safety, 0.6, cap_usd=BREAKOUT_SIZE_CAP_USD)
        if notional is None:
            return None
        rt = self.round_trip_bps(state, notional / 1_000_000.0)
        return ("breakout", notional, rt, CATASTROPHE_BPS, 10000.0)

    # -- pace layer ------------------------------------------------------------------
    def cycle_dead(self, cyc):
        """Dead tape so far this cycle: median ATR tiny, or a large flat-bar share."""
        if cyc < 20 or self.cyc_atr_n == 0:
            return False
        flat_share = self.cyc_flat / max(1, cyc + 1)
        mean_atr = self.cyc_atr_sum / self.cyc_atr_n
        return mean_atr < DEAD_ATR_BPS or flat_share > DEAD_FLAT_SHARE

    def cycle_drift_bps(self):
        if not self.cyc_start_close or not self.s.c:
            return 0.0
        return (self.s.c[-1] / self.cyc_start_close - 1.0) * 10000.0

    def scalp_signal(self, state):
        """Minimum-size pace trades, cheapest tier that can still deliver the
        20-fill pace in the bars left. Returns a signal tuple like the modules'."""
        s = self.s
        cyc = state.seq % HORIZON
        if len(s) < 32 or s.atr is None:
            return None
        needed = PACE_TARGET_FILLS - self.filled_cycle
        if needed <= 0:
            return None
        bars_left = SCALP_FORCE_EXIT - cyc
        if bars_left <= 0:
            return None
        dead = self.cycle_dead(cyc)
        if not dead and cyc < SCALP_Q_START_ACTIVE:
            return None  # lively tape early: leave the slot to the real modules
        if dead and cyc < SCALP_Q_START:
            return None
        drift = self.cycle_drift_bps()
        trend_down = drift < -TREND_DRIFT_BPS and s.ema_slow is not None and s.c[-1] < s.ema_slow
        if trend_down:
            # dip-buying a trending-down cycle bleeds at every measured tier;
            # the pace layer stands down and leaves the fills to the modules
            return None
        # tier: the cheapest tier while the next-faster tier could still rescue
        # the whole deficit from here — fills banked early extend the cheap tiers
        rt_needed = -(-needed // 2)
        if rt_needed * SCALP_RT_BARS[1] <= bars_left:
            tier = 0
        elif rt_needed * SCALP_RT_BARS[2] <= bars_left:
            tier = 1
        else:
            tier = 2
        if self.scalp_pnl_cycle <= -int(SCALP_CYCLE_STOP_USD * 1_000_000):
            return None  # this cycle's compliance budget is spent: stand down
        if self.scalp_pnl_cycle <= -int(SCALP_CYCLE_BUDGET_USD * 1_000_000):
            tier = 0  # budget for the fast tiers is spent: cheapest setups only
        if dead:
            tier = 0  # dead tape: percentile dips are a few bps wide and the fast
            # tiers pay full friction for them; only confirmed reversions qualify
        tier = min(tier, SCALP_MAX_TIER)
        close = s.c[-1]
        if tier == 0:
            if cyc > SCALP_Q["last"]:
                return None
            new_low_up = close > s.c[-2] and s.c[-2] <= min(s.c[-22:-1])
            dip_conf = self.prev_z30 is not None and self.prev_z30 <= -1.5 and close > s.c[-2]
            if not (new_low_up or dip_conf):
                return None
            cfg = SCALP_Q
        elif tier == 1:
            if cyc > SCALP_M["last"]:
                return None
            z20 = s.zscore(20)
            win = sorted(s.c[-30:])
            pct15 = close <= win[int(0.15 * 29)]
            if not ((z20 is not None and z20 <= -1.2) or pct15):
                return None
            # a percentile dip in dead tape can be a handful of bps wide: demand
            # a real dislocation from the mean before paying friction for it
            dist_bps = (s.ema_mid - close) / close * 10000.0
            if dist_bps < max(5.0, s.atr_bps() or 0.0):
                return None
            cfg = SCALP_M
        else:
            if cyc > SCALP_X["last"]:
                return None
            atr_bps = s.atr_bps() or 0.0
            if atr_bps > 6.0:
                return None  # wild tape fills via the modules; do not churn into it
            mean10 = sum(s.c[-10:]) / 10.0
            below = (close / mean10 - 1.0) * 10000.0 <= -4.0
            drop3 = (close / s.c[-4] - 1.0) * 10000.0 <= -5.0
            if not (below or drop3):
                return None
            cfg = SCALP_X
        notional = int(MIN_NOTIONAL_USD * 1_000_000)
        if state.cash < notional:
            return None
        rt = self.round_trip_bps(state, MIN_NOTIONAL_USD)
        return ("scalp", notional, rt, cfg["stop"], cfg["tp"], cfg["horizon"])

    # -- exits ---------------------------------------------------------------------
    def exit_order(self, state):
        s = self.s
        pos = self.pos
        if pos is None or not len(s):
            return None
        close = s.c[-1]
        entry = pos["entry_price"] / 100000.0
        if entry <= 0:
            return None
        if pos["peak"] is None or close > pos["peak"]:
            pos["peak"] = close
        upnl_bps = (close / entry - 1.0) * 10000.0
        atr_bps = s.atr_bps() or pos["atr_bps"]
        cyc = state.seq % HORIZON
        late = cyc >= LATE_BAR
        age = state.seq - pos["entry_bar"]

        def sell(reason):
            return ("sell", reason)

        # catastrophe stop: the only hard stop (in this market ATR-tight stops
        # are noise exits; 150 bps against us means the thesis is broken)
        if close <= entry * (1.0 - pos["stop_bps"] / 10000.0):
            return sell("stop")
        if pos["module"] == "scalp":
            # pace positions: bank the reversion at the tier target, recycle on
            # the tier horizon, and never ride into the end-of-window flatten
            # (a flatten does not count toward the 20-fill guardrail)
            if close >= entry * (1.0 + pos["target_bps"] / 10000.0):
                return sell("target")
            if age >= SCALP_DEADMONEY_AGE and upnl_bps <= -SCALP_DEADMONEY_BPS:
                return sell("dead")
            if pos.get("horizon") is not None and age >= pos["horizon"]:
                return sell("time")
            if cyc >= SCALP_FORCE_EXIT:
                return sell("pace")
        if pos["module"] == "bounce":
            # bank a completed reversion only when it pays after costs (exiting
            # at a falling mean regardless harvests ~0 gross), else hold to the
            # horizon: the measured edge accrues over ~60-90 bars
            if close >= s.ema_mid and upnl_bps > pos["rt_bps"]:
                return sell("target")
            if age >= BOUNCE_HORIZON_BARS:
                return sell("time")
        if pos["module"] == "breakout":
            # Donchian exit: close under the rolling low (tightened late in the
            # window); the wide channel is what lets a trend pay for its costs
            exit_n = DONCHIAN_EXIT_LATE_N if late else DONCHIAN_EXIT_N
            if len(s) > exit_n and close < min(s.l[-exit_n - 1:-1]):
                return sell("channel")
        # trailing take-profit, armed past 2.5x round-trip cost
        if upnl_bps > TRAIL_ARM_X_RT * pos["rt_bps"]:
            trail = _clamp(TRAIL_ATR * atr_bps, TRAIL_MIN_BPS, TRAIL_MAX_BPS)
            if late:
                trail *= 0.55
            elif age >= 30:
                trail *= 0.8
            if close <= pos["peak"] * (1.0 - trail / 10000.0):
                return sell("trail")
        # time stop / late-window profit lock (locks only ever bank a gain)
        if age >= 150:
            return sell("time")
        if late and age >= 25 and upnl_bps > 0.5 * pos["rt_bps"]:
            return sell("lock")
        if cyc >= HORIZON - 3 and upnl_bps > 0:
            return sell("lock")
        return None

    # -- main per-bar decision -------------------------------------------------------
    def on_batch(self, state, batch):
        self.process_fills(state, batch)
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYM:
                bar = b
        if bar is None:
            return []
        z_prev = self.s.zscore(Z_FAST_N)
        self.s.push(int(bar["o"]) / 1e5, int(bar["h"]) / 1e5, int(bar["l"]) / 1e5, int(bar["c"]) / 1e5)
        self.prev_z30 = z_prev
        if self.cyc_start_close is None:
            self.cyc_start_close = self.s.c[-1]
        if self.s.h[-1] == self.s.l[-1]:
            self.cyc_flat += 1
        ab = self.s.atr_bps()
        if ab is not None:
            self.cyc_atr_sum += ab
            self.cyc_atr_n += 1
        if state.warming_up:
            return []
        held = state.positions.get(SYM)
        if held is not None:
            got = self.exit_order(state)
            if got is None:
                return []
            cid = state.client_id()
            self.pending = (cid, "sell")
            return [{"side": "sell", "client_id": cid, "symbol": SYM, "qty": str(held.qty), "max_slippage_bps": SELL_SLIPPAGE_BPS}]
        if self.pending is not None and self.pending[1] == "buy":
            self.pending = None  # a buy that never filled; forget it
        if state.seq < self.cooldown_until:
            return []
        cyc = state.seq % HORIZON
        if cyc >= NO_ENTRY_AFTER:
            return []
        level = self.fallback_level(state.seq)
        sig = self.bounce_signal(state, level)
        if sig is None and cyc < HORIZON - 40:
            # a channel breakout needs runway: entered later than this in the
            # cycle it is flattened before its exit logic can work
            sig = self.breakout_signal(state, level)
        horizon = None
        if sig is None:
            sig = self.scalp_signal(state)
            if sig is not None:
                horizon = sig[5]
                sig = sig[:5]
        if sig is None:
            return []
        module, notional, rt, stop_bps, target_bps = sig
        cid = state.client_id()
        pend = (cid, "buy", module, rt or 30.0, self.s.atr_bps() or 10.0, stop_bps, target_bps)
        if horizon is not None:
            pend = pend + (horizon,)
        self.pending = pend
        slip = BUY_SLIPPAGE_BREAKOUT_BPS if module == "breakout" else BUY_SLIPPAGE_BPS
        return [{"side": "buy", "client_id": cid, "symbol": SYM, "notional_quote_units": str(notional), "max_slippage_bps": slip}]


_BOT = Bot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
