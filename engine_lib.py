"""Shared, plain-Python (no pandas) indicators and scoring for the tech engine.
Used by the backtest (box) and by the live recommender (Pi)."""
import json, math, os

HERE = os.path.dirname(os.path.abspath(__file__))
TICKERS = "TSM AAPL GOOGL MSFT NVDA AMZN AVGO META TSLA MU AMD CSCO ASML PLTR PANW ORCL INTC ANET IBM TXN".split()


def load_cached(t, folder=None):
    """Return dict date->(open, high, low, close) from a cached /s/ohlc 10y file, split-adjusted close."""
    import datetime as dt
    folder = folder or os.path.join(HERE, "data")
    j = json.load(open(os.path.join(folder, "ohlc_%s_10y.json" % t)))
    out = {}
    for p in j["pts"]:
        if p[4] is None:
            continue
        d = dt.datetime.fromtimestamp(p[0], dt.timezone.utc).strftime("%Y-%m-%d")
        out[d] = (p[1], p[2], p[3], p[4])
    return out


def sma(xs, n, i):
    if i + 1 < n:
        return None
    s = xs[i - n + 1:i + 1]
    if any(v is None for v in s):
        return None
    return sum(s) / n


def ret(xs, i, n):
    if i - n < 0 or xs[i] is None or xs[i - n] is None or xs[i - n] == 0:
        return None
    return xs[i] / xs[i - n] - 1


def rsi(xs, i, n=14):
    """Wilder RSI using the last ~5n changes."""
    if i < n + 1:
        return None
    start = max(1, i - 5 * n)
    gains = losses = None
    for k in range(start, i + 1):
        if xs[k] is None or xs[k - 1] is None:
            continue
        ch = xs[k] - xs[k - 1]
        g, l = max(ch, 0), max(-ch, 0)
        if gains is None:
            gains, losses = g, l
        else:
            gains = (gains * (n - 1) + g) / n
            losses = (losses * (n - 1) + l) / n
    if gains is None:
        return None
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + gains / losses)


def volatility(xs, i, n=60):
    if i - n < 1:
        return None
    rs = []
    for k in range(i - n + 1, i + 1):
        if xs[k] is None or xs[k - 1] is None:
            return None
        rs.append(xs[k] / xs[k - 1] - 1)
    m = sum(rs) / n
    return math.sqrt(sum((r - m) ** 2 for r in rs) / (n - 1)) * math.sqrt(252)


def atr_pct(high, low, close, i, n=14):
    if i < n + 1:
        return None
    trs = []
    for k in range(i - n + 1, i + 1):
        if None in (high[k], low[k], close[k - 1]):
            return None
        trs.append(max(high[k] - low[k], abs(high[k] - close[k - 1]), abs(low[k] - close[k - 1])))
    return (sum(trs) / n) / close[i]


def pct_rank(values):
    """Percentile rank 0..1 among non-None values (average ties)."""
    idx = [k for k, v in enumerate(values) if v is not None]
    out = [None] * len(values)
    if len(idx) <= 1:
        for k in idx:
            out[k] = 0.5
        return out
    for k in idx:
        less = sum(1 for m in idx if values[m] < values[k])
        eq = sum(1 for m in idx if values[m] == values[k]) - 1
        out[k] = (less + eq / 2) / (len(idx) - 1)
    return out


def features_at(P, i, spy):
    """P: dict ticker -> dict(close, high, low) lists aligned to dates. Returns dict ticker -> features."""
    F = {}
    spy_m6 = ret(spy, i, 126)
    for t, s in P.items():
        c = s["close"]
        if i >= len(c) or c[i] is None:
            continue
        m12_1 = None
        if i - 252 >= 0 and c[i - 252] and c[i - 21]:
            m12_1 = c[i - 21] / c[i - 252] - 1
        hi_win = [h for h in s["high"][max(0, i - 251):i + 1] if h is not None]
        hi52 = max(hi_win) if hi_win else None
        m6 = ret(c, i, 126)
        F[t] = dict(
            close=c[i], m1=ret(c, i, 21), m3=ret(c, i, 63), m6=m6, m12_1=m12_1,
            sma50=sma(c, 50, i), sma200=sma(c, 200, i), rsi=rsi(c, i), vol=volatility(c, i),
            atr=atr_pct(s["high"], s["low"], c, i),
            off_high=(c[i] / hi52 - 1) if hi52 else None,
            rs_spy=(m6 - spy_m6) if (m6 is not None and spy_m6 is not None) else None,
        )
    # relative strength vs peers: percentile of 6m return within the universe
    ts = list(F)
    pr = pct_rank([F[t]["m6"] for t in ts])
    for t, p in zip(ts, pr):
        F[t]["rs_peers"] = p
    return F


def tech_score(f):
    """0..100 technical score. Momentum (12-1 and 6m), trend vs 50/200-day, relative strength vs peers,
    RSI health, lower volatility."""
    parts, w = [], []
    def add(v, wt):
        if v is not None:
            parts.append(v); w.append(wt)
    mom = f["m12_1"] if f["m12_1"] is not None else f["m6"]
    add(None if mom is None else max(0, min(1, 0.5 + mom)), 0.30)
    tr = 0.0; n = 0
    if f["sma200"] is not None:
        tr += 1.0 if f["close"] > f["sma200"] else 0.0; n += 1
    if f["sma50"] is not None and f["sma200"] is not None:
        tr += 1.0 if f["sma50"] > f["sma200"] else 0.0; n += 1
    if f["sma50"] is not None:
        tr += 1.0 if f["close"] > f["sma50"] else 0.0; n += 1
    add(tr / n if n else None, 0.25)
    add(f["rs_peers"], 0.25)
    if f["rsi"] is not None:
        r = f["rsi"]
        add(1.0 if 45 <= r <= 70 else (0.6 if 35 <= r < 45 or 70 < r <= 80 else 0.3), 0.10)
    add(None if f["vol"] is None else max(0, min(1, 1 - (f["vol"] - 0.2) / 0.6)), 0.10)
    return 100 * sum(p * x for p, x in zip(parts, w)) / sum(w) if w else None

# ---------------------------------------------------------------- shared rule pieces (backtest and live)

NAMES = {
    "TSM": "Taiwan Semiconductor (TSMC)", "AAPL": "Apple", "GOOGL": "Alphabet (Google)", "MSFT": "Microsoft",
    "NVDA": "Nvidia", "AMZN": "Amazon", "AVGO": "Broadcom", "META": "Meta (Facebook)", "TSLA": "Tesla",
    "MU": "Micron", "AMD": "AMD", "CSCO": "Cisco", "ASML": "ASML", "PLTR": "Palantir",
    "PANW": "Palo Alto Networks", "ORCL": "Oracle", "INTC": "Intel", "ANET": "Arista Networks",
    "IBM": "IBM", "TXN": "Texas Instruments", "SPY": "S&P 500 fund (SPY)",
}


def mom_value(f):
    """Rise over the past year, leaving out the latest month (falls back to 6 months if a year is missing)."""
    if f.get("m12_1") is not None:
        return f["m12_1"]
    return f.get("m6")


def crash_lows(spy):
    """SPY crash lows, found without hindsight.
    A spell starts when SPY closes >=15% below its running high; the low is the lowest close in the spell.
    The low is 'confirmed' on the first day SPY is back within 5% of its high.
    Returns list of (low_index, confirmed_index)."""
    out = []
    peak = None
    in_dd = False
    trough = None
    for k, v in enumerate(spy):
        if v is None:
            continue
        peak = v if peak is None else max(peak, v)
        dd = v / peak - 1
        if dd <= -0.15:
            if not in_dd:
                in_dd = True
                trough = k
            elif v < spy[trough]:
                trough = k
        elif in_dd and dd >= -0.05:
            out.append((trough, k))
            in_dd = False
    return out


def rebound_leaders(P, spy, i, horizon=63):
    """TSY rebound-leader measure at day i: each stock's average gain over the 3 months (63 trading days)
    after earlier SPY crash lows. Uses only lows that were confirmed AND whose 3-month rebound had
    finished by day i, so nothing from the future is used. Returns (dict ticker -> avg gain or None, lows used)."""
    used = [lo for lo, conf in crash_lows(spy[:i + 1]) if conf <= i and lo + horizon <= i]
    res = {}
    for t, s in P.items():
        c = s["close"]
        g = [c[lo + horizon] / c[lo] - 1 for lo in used
             if lo + horizon < len(c) and c[lo] and c[lo + horizon] is not None]
        res[t] = sum(g) / len(g) if g else None
    return res, used


def rebound_window(spy, i):
    """True when a market fall is recovering: SPY is >=10% below its 52-week high but has risen >=5%
    from its lowest close of the last 60 days."""
    win = [v for v in spy[max(0, i - 251):i + 1] if v is not None]
    lo60 = [v for v in spy[max(0, i - 59):i + 1] if v is not None]
    if spy[i] is None or len(win) < 60 or len(lo60) < 20:
        return False
    return spy[i] / max(win) - 1 <= -0.10 and spy[i] / min(lo60) - 1 >= 0.05


def rank_rule(rule, F, reb=None):
    """Order the stocks best-first for a rule. Returns (ordered, eligible_longs or None).
    rule: MOM, MOM200 (momentum, longs must be above 200-day average), MOMREB (momentum + rebound leaders),
    REBLEAD (rebound leaders only)."""
    ts = [t for t in F if F[t]["sma200"] is not None and mom_value(F[t]) is not None]
    if rule in ("MOM", "MOM200"):
        o = sorted(ts, key=lambda t: mom_value(F[t]), reverse=True)
        elig = [t for t in o if F[t]["close"] > F[t]["sma200"]] if rule == "MOM200" else None
        return o, elig
    if rule in ("MOMREB", "REBLEAD"):
        reb = reb or {}
        have = [t for t in ts if reb.get(t) is not None]
        if not have or rule == "REBLEAD":
            if not have:
                return sorted(ts, key=lambda t: mom_value(F[t]), reverse=True), None
            return sorted(ts, key=lambda t: reb[t], reverse=True), None
        pm = dict(zip(ts, pct_rank([mom_value(F[t]) for t in ts])))
        pr = dict(zip(ts, pct_rank([reb.get(t) for t in ts])))
        o = sorted(ts, key=lambda t: ((pm[t] or 0) + (pr[t] if pr[t] is not None else 0.5)) / 2, reverse=True)
        return o, None
    raise ValueError(rule)


def picks(rule, F, reb=None, topn=5):
    """Long and short lists for a rule. MOM200: the top 5 by momentum that are above their 200-day
    average (fewer than 5, rest in cash, if some are below)."""
    o, elig = rank_rule(rule, F, reb)
    L = (elig if elig is not None else o)[:topn]
    return L, o[-topn:][::-1], o
