#!/usr/bin/env python3
"""Tech engine: current BUY / HOLD / SELL recommendations for 20 large tech stocks.

Plain Python (standard library only), light enough for a Pi Zero W.
Prices: Cloudflare Worker /s/ohlc (daily, 10 years). No yfinance, no direct Yahoo.
Outputs (in ./results): recommendations.csv, recommendations.json, dashboard.json, report.md.

Rule (the one backtested, chosen on the train period only): momentum rotation, checked once a week at the
last trading day of the week. Buy the 5 stocks with the biggest rise over the past year, leaving out the
latest month; the bottom 5 are sell candidates. No 200-day filter. TSY quality is a CURRENT overlay that can
move a borderline call by one notch; it is untested and not in the backtest.
Signals only. Not investment advice."""
import csv, datetime as dt, json, math, os, sys, time, urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_lib as E

HERE = E.HERE
OUT = os.path.join(HERE, "results")
WORKER = os.environ.get("TECH_WORKER", "https://atalaya-data.djancom.workers.dev")
LONDON = ZoneInfo("Europe/London")
TOPN = 5
RULE = "MOM"          # set from results/chosen.json if present (written by backtest_variants.py)
FREQ = "weekly"


def get_json(path, tries=3):
    req = urllib.request.Request(WORKER + path, headers={"User-Agent": "tech-engine/0.2"})
    for k in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.load(r)
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(3)


def fetch_daily(t, rng="10y", offline=False):
    cache = os.path.join(HERE, "data", "live_%s.json" % t)
    if offline:
        j = json.load(open(cache))
    else:
        j = get_json("/s/ohlc?t=%s&interval=1d&range=%s" % (t, rng))
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        json.dump(j, open(cache, "w"))
    rows = []
    for p in j["pts"]:
        if p[4] is None:
            continue
        d = dt.datetime.fromtimestamp(p[0], dt.timezone.utc).strftime("%Y-%m-%d")
        rows.append((d, p[1], p[2], p[3], p[4]))
    return rows


def load_json(path, default):
    try:
        return json.load(open(path))
    except Exception:
        return default


def pct(x, d=1):
    return None if x is None else round(x * 100, d)


def signal_index(dates, today, freq):
    """Index of the last completed weekly (or monthly) signal day, as in the backtest."""
    ds = [dt.date.fromisoformat(d) for d in dates]
    last = ds[-1]
    if freq == "monthly":
        key = lambda d: (d.year, d.month)
    else:
        key = lambda d: d.isocalendar()[:2]
    # the period is finished if a later period has started (today or a later data date) or it is the weekend
    finished = key(today) > key(last) or (freq == "weekly" and today.weekday() >= 5 and key(today) == key(last))
    if finished:
        return len(ds) - 1
    k = len(ds) - 1
    while k >= 0 and key(ds[k]) == key(last):
        k -= 1
    return max(k, 0)


def one_year_return(dates, c, i):
    """1-year change matching the Worker's 1-year chart: from the first close AFTER the same date a year earlier."""
    d = dt.date.fromisoformat(dates[i])
    try:
        ago = d.replace(year=d.year - 1)
    except ValueError:
        ago = d.replace(year=d.year - 1, day=28)
    a = ago.isoformat()
    for k in range(i, -1, -1):
        if dates[k] <= a:
            j = k + 1
            return c[i] / c[j] - 1 if j <= i and c[j] else None
    return None


# ------------------------------------------------------------------ TSY quality rating (current, untested)
def tsy_ratings(fa):
    chip = load_json(os.path.join(HERE, "tsy", "chip_fundamentals.json"), {})
    ai = load_json(os.path.join(HERE, "tsy", "ai_fundamentals.json"), {})
    ai_rows = {r.get("ticker"): r for r in ai.get("rows", [])}
    out = {}
    for t in E.TICKERS:
        checks, src = [], []
        r = ai_rows.get(t)
        if r and r.get("score") is not None:
            src.append("TSY AI scorecard")
            for k, v in (r.get("tests") or {}).items():
                checks.append(1 if v.get("mark") == "pass" else 0)
        if t in chip.get("sales_yoy_pct", {}) and chip["sales_yoy_pct"][t] is not None:
            src.append("TSY chip screen")
            s = chip["sales_yoy_pct"][t]
            checks.append(1 if s >= 15 else 0)          # sales growth at least the S&P 500's 15%
            pe = chip.get("pe_2027", {}).get(t)
            if pe is not None:
                checks.append(1 if pe <= 19.8 else 0)   # 2027 P/E under 19.8
            if t in chip.get("tags", {}):
                checks.append(0)
        if checks:
            rating = round(5.0 * sum(checks) / len(checks), 1)
            out[t] = dict(rating=rating, source=" + ".join(src), checks=len(checks), passed=sum(checks))
            continue
        # no TSY data: same kinds of checks from free Worker data, where available
        f = ((fa.get(t, {}).get("fund") or {}).get("rows") or {}).get(t) or {}
        if f.get("pe") is not None and f.get("pe_type") == "F":
            rating = 5.0 if f["pe"] < 19.8 else 0.0
            out[t] = dict(rating=rating, source="Worker forward P/E %.1f (no TSY data)" % f["pe"], checks=1,
                          passed=int(f["pe"] < 19.8))
        else:
            note = "No TSY data"
            if f.get("pe") is not None:
                note += "; Worker gives only a trailing P/E (%.1f), not the forward P/E TSY uses" % f["pe"]
            else:
                note += "; no Worker valuation data"
            out[t] = dict(rating=None, source=note, checks=0, passed=0)
    return out


def tsy_label(q):
    if q["rating"] is None:
        return "none"
    return "good" if q["rating"] >= 3.5 else ("poor" if q["rating"] <= 1.5 else "middling")


LADDER = ["SELL", "HOLD", "BUY"]


def main():
    offline = "--offline" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    chosen = load_json(os.path.join(OUT, "chosen.json"), {})
    rule_name = chosen.get("chosen", "MOM_weekly")
    rule = rule_name.rsplit("_", 1)[0]
    freq = "monthly" if rule_name.endswith("monthly") else "weekly"

    series, errors = {}, {}
    for t in E.TICKERS + ["SPY"]:
        try:
            series[t] = fetch_daily(t, offline=offline)
        except Exception as ex:
            errors[t] = str(ex)
            try:
                series[t] = fetch_daily(t, offline=True)
                errors[t] += " (used cached copy)"
            except Exception:
                pass
    if "SPY" not in series:
        print("no SPY data", errors); sys.exit(1)
    dates = [r[0] for r in series["SPY"]]

    def aligned(t, k):
        m = {r[0]: r[k] for r in series.get(t, [])}
        return [m.get(d) for d in dates]
    P = {t: dict(close=aligned(t, 4), high=aligned(t, 2), low=aligned(t, 3)) for t in E.TICKERS if t in series}
    spy = aligned("SPY", 4)
    i = len(dates) - 1
    today = dt.datetime.now(LONDON).date()
    si = signal_index(dates, today, freq)

    F = E.features_at(P, i, spy)                  # latest prices, for levels and display
    FS = E.features_at(P, si, spy)                # signal day, for the rule
    reb, lows_used = E.rebound_leaders(P, spy, si)
    L, S, ranked = E.picks(rule, FS, reb, TOPN)
    n = len(ranked)

    fa = {}
    if not offline:
        for t in E.TICKERS:
            row = {}
            for k in ("fund", "analyst"):
                try:
                    row[k] = get_json("/s/%s?t=%s" % (k, t))
                except Exception as ex:
                    row[k] = {"error": str(ex)}
            fa[t] = row
        json.dump(fa, open(os.path.join(HERE, "data", "fund_analyst_snapshot.json"), "w"))
    else:
        fa = load_json(os.path.join(HERE, "data", "fund_analyst_snapshot.json"), {})
    tsy = tsy_ratings(fa)

    bt = load_json(os.path.join(HERE, "backtest_summary.json"), {})
    conf_base = bt.get("confidence", "LOW")
    when = "week" if freq == "weekly" else "month"

    rows = []
    for t in E.TICKERS:
        if t not in F:
            rows.append(dict(ticker=t, name=E.NAMES.get(t, t), action="NO DATA", reasons="price data unavailable"))
            continue
        f = F[t]
        rank = ranked.index(t) + 1 if t in ranked else None
        tech = E.tech_score(f)
        if t in L:
            base = "BUY"
        elif t in S:
            base = "SELL"
        else:
            base = "HOLD"
        q = tsy.get(t, dict(rating=None, source="No TSY data"))
        lab = tsy_label(q)
        action, change = base, ""
        borderline = rank is not None and rank in (TOPN, TOPN + 1, n - TOPN, n - TOPN + 1)
        if borderline and q["rating"] is not None:
            k = LADDER.index(base)
            if lab == "good" and base != "BUY" and rank in (TOPN + 1, n - TOPN + 1):
                action = LADDER[k + 1]
            elif lab == "poor" and base != "SELL" and rank in (TOPN, n - TOPN):
                action = LADDER[k - 1]
            if action != base:
                change = "TSY quality %s (%s/5): %s -> %s" % (lab, q["rating"], base, action)
        mv = E.mom_value(FS[t]) if t in FS else None
        # short reason
        if rank is None:
            short = "not enough price history"
        elif base == "BUY":
            short = "Top 5 for rise over the past year, leaving out the latest month"
        elif base == "SELL":
            short = "Bottom 5 for rise over the past year, leaving out the latest month"
        else:
            short = "Middle of the pack (rank %d of %d)" % (rank, n)
        if change:
            short += "; changed by TSY"
        # details
        det = []
        if rank is not None:
            det.append("Rank %d of %d by rise over the past year, leaving out the latest month%s." % (
                rank, n, "" if mv is None else " (%+.1f%%)" % (mv * 100)))
        det.append("Rule call from the %s ending %s: %s." % (when, dates[si], base))
        if f["sma200"] is not None:
            det.append("Price is %s its 200-day average (shown for information; the tested rule does not use it)." % (
                "above" if f["close"] > f["sma200"] else "below"))
        if f["off_high"] is not None:
            det.append("%.0f%% below its 52-week high." % (-f["off_high"] * 100))
        if reb.get(t) is not None:
            det.append("Average 3-month rise after earlier market lows: %+.0f%%." % (reb[t] * 100))
        if q["rating"] is not None:
            det.append("TSY quality %s/5 (%s), from %s. Untested." % (q["rating"], lab, q["source"]))
        else:
            det.append(q["source"] + ".")
        if change:
            det.append("Borderline call moved one step by TSY quality: " + change + ".")
        elif borderline:
            det.append("Borderline call, but TSY quality did not change it.")
        a = fa.get(t, {}).get("analyst") or {}
        if a.get("mean") and a.get("px"):
            det.append("Analysts' average price target %.0f against %.0f now (for information only)." % (a["mean"], a["px"]))

        c = f["close"]
        rng = (f["atr"] or 0.03) * c          # average daily price swing, 14 days
        row = dict(ticker=t, name=E.NAMES.get(t, t), action=action, base_action=base, tsy_change=change,
                   tsy_rating=q["rating"], tsy_source=q["source"], score=None if tech is None else round(tech, 1),
                   rank=rank, close=round(c, 2), momentum=pct(mv),
                   rebound_avg=None if reb.get(t) is None else pct(reb[t]),
                   m1=pct(f["m1"]), m3=pct(f["m3"]), m6=pct(f["m6"]), off_high=pct(f["off_high"]),
                   above_200=(f["sma200"] is not None and f["close"] > f["sma200"]),
                   short_reason=short, details=det, side="short" if action == "SELL" else "long")
        if action == "SELL":
            stop = c + 3 * rng
            if f["sma50"] is not None and f["sma50"] > c:
                stop = min(stop, max(f["sma50"], c + 1.5 * rng))
            risk = stop - c
            row.update(entry_low=round(c - 0.25 * rng, 2), entry_high=round(c + 0.5 * rng, 2),
                       stop=round(stop, 2), target=round(max(0.01, c - 2 * risk), 2))
        else:
            stop = c - 3 * rng
            if f["sma50"] is not None and f["sma50"] < c:
                stop = max(stop, min(f["sma50"], c - 1.5 * rng))
            risk = c - stop
            row.update(entry_low=round(c - 0.5 * rng, 2), entry_high=round(c + 0.25 * rng, 2),
                       stop=round(stop, 2), target=round(c + 2 * risk, 2))
        rows.append(row)

    order = {"BUY": 0, "HOLD": 1, "SELL": 2, "NO DATA": 3}
    rows.sort(key=lambda r: (order.get(r["action"], 4), r.get("rank") or 99))
    now = dt.datetime.now(LONDON)
    rule_txt = ("Checked once a %s: buy the 5 stocks with the biggest rise over the past year, leaving out the latest month; "
                "the bottom 5 are sells. Same rule as the backtest. TSY quality can move a borderline call one step (untested)." % when)
    meta = dict(updated_uk=now.strftime("%Y-%m-%d %H:%M %Z"), data_date=dates[-1], signal_date=dates[si],
                confidence=conf_base, rule=rule_txt, rule_name=rule_name, errors=errors,
                note="Backtest costs 0.1% each way (also shown at 0.5%).",
                short_note="Shorting failed in the backtest, so SELL calls mainly mean: sell if you hold it.")
    cols = ["ticker", "name", "action", "base_action", "tsy_change", "tsy_rating", "tsy_source", "score", "rank", "close",
            "entry_low", "entry_high", "stop", "target", "side", "momentum", "rebound_avg", "m1", "m3", "m6", "off_high",
            "above_200", "short_reason"]
    with open(os.path.join(OUT, "recommendations.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    json.dump(dict(meta=meta, rows=rows), open(os.path.join(OUT, "recommendations.json"), "w"), indent=1)

    lines = ["# Tech engine recommendations", "",
             "Updated %s (UK). Prices to %s close. Rule checked at the %s close of %s. Confidence: **%s**." % (
                 meta["updated_uk"], dates[-1], when, dates[si], conf_base), "", "Rule: %s" % rule_txt, "",
             meta["short_note"], "Signals only, not investment advice.", "",
             "| Stock | Call | Rank | Close | Entry zone | Stop | Target | Why |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["action"] == "NO DATA":
            lines.append("| %s | NO DATA | | | | | | %s |" % (r["name"], r["reasons"])); continue
        lines.append("| %s (%s) | %s | %s | %s | %s-%s | %s | %s | %s |" % (
            r["name"], r["ticker"], r["action"], r["rank"], r["close"], r["entry_low"], r["entry_high"],
            r["stop"], r["target"], r["short_reason"]))
    open(os.path.join(OUT, "report.md"), "w").write(chr(10).join(lines) + chr(10))

    write_dashboard(dates, P, spy, F, rows, meta, bt, ranked, L, S, reb, lows_used)
    print("wrote", OUT, meta["updated_uk"], "signal", dates[si], "errors:", errors)


def write_dashboard(dates, P, spy, F, rows, meta, bt, ranked, L, S, reb, lows_used):
    i = len(dates) - 1
    start = max(0, i - 504)
    charts = {}
    for t, s in P.items():
        c = s["close"]
        s50 = [E.sma(c, 50, k) for k in range(start, i + 1)]
        s200 = [E.sma(c, 200, k) for k in range(start, i + 1)]
        charts[t] = dict(dates=dates[start:], close=[None if v is None else round(v, 2) for v in c[start:]],
                         sma50=[None if v is None else round(v, 2) for v in s50],
                         sma200=[None if v is None else round(v, 2) for v in s200])
    heat = []
    for t, s in P.items():
        c = s["close"]
        heat.append(dict(ticker=t, name=E.NAMES.get(t, t), w1=pct(E.ret(c, i, 5)), m1=pct(E.ret(c, i, 21)),
                         m3=pct(E.ret(c, i, 63)), y1=pct(one_year_return(dates, c, i))))
    scatter = [dict(ticker=t, m6=pct(F[t]["m6"]), off_high=pct(F[t]["off_high"])) for t in F]
    rets = {}
    for t, s in list(P.items()) + [("SPY", dict(close=spy))]:
        c = s["close"]
        rets[t] = [None if (c[k] is None or c[k - 1] is None) else c[k] / c[k - 1] - 1 for k in range(i - 125, i + 1)]
    names = list(rets)

    def corr(a, b):
        pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
        if len(pairs) < 20:
            return None
        mx = sum(p[0] for p in pairs) / len(pairs); my = sum(p[1] for p in pairs) / len(pairs)
        sxy = sum((p[0] - mx) * (p[1] - my) for p in pairs)
        sxx = sum((p[0] - mx) ** 2 for p in pairs); syy = sum((p[1] - my) ** 2 for p in pairs)
        return round(sxy / math.sqrt(sxx * syy), 2) if sxx > 0 and syy > 0 else None
    cmat = [[corr(rets[a], rets[b]) for b in names] for a in names]

    by = {r["ticker"]: r for r in rows}
    keys = ("ticker", "name", "action", "score", "close", "m1", "m3", "m6", "momentum", "off_high", "stop", "target",
            "entry_low", "entry_high", "side")
    longs = [t for t in ranked[:TOPN]]
    shorts = [t for t in ranked[-TOPN:]][::-1]
    side = lambda ts: [{k: by.get(t, {}).get(k) for k in keys} for t in ts]
    rel = dict(dates=dates[i - 126:i + 1], longs=[], shorts=[])
    for grp, key in ((longs, "longs"), (shorts, "shorts")):
        base = {t: P[t]["close"][i - 126] for t in grp if P[t]["close"][i - 126]}
        for k in range(i - 126, i + 1):
            vals = [P[t]["close"][k] / base[t] for t in base if P[t]["close"][k] is not None]
            rel[key].append(round(100 * sum(vals) / len(vals), 2) if vals else None)

    # TSY rebound panel: earlier crash lows and the 3-month rise after each
    lows = lows_used[-4:]
    panel = dict(lows=[dates[k] for k in lows], rows=[])
    for t, s in list(P.items()) + [("SPY", dict(close=spy))]:
        c = s["close"]
        g = [pct(c[k + 63] / c[k] - 1) if c[k] and k + 63 < len(c) and c[k + 63] else None for k in lows]
        panel["rows"].append(dict(ticker=t, name=E.NAMES.get(t, t), gains=g))
    spy_g = panel["rows"][-1]["gains"]
    for r in panel["rows"]:
        ok = [g for g in r["gains"] if g is not None]
        r["avg"] = round(sum(ok) / len(ok), 1) if ok else None
        r["beat_spy"] = sum(1 for g, s in zip(r["gains"], spy_g) if g is not None and s is not None and g > s)
    panel["rows"].sort(key=lambda r: r["avg"] or -999, reverse=True)

    dash = dict(meta=meta, rows=rows, charts=charts, heatmap=heat, scatter=scatter,
                correlation=dict(names=names, matrix=cmat),
                long_short=dict(longs=side(longs), shorts=side(shorts), relative=rel),
                backtest=bt, names=E.NAMES,
                tsy=dict(rebounds=panel, chip=load_json(os.path.join(HERE, "tsy", "chip_fundamentals.json"), {}),
                         ai=load_json(os.path.join(HERE, "tsy", "ai_fundamentals.json"), {})))
    for curves in (os.path.join(OUT, "equity_curves.csv"), os.path.join(HERE, "results_equity_curves.csv")):
        if os.path.exists(curves):
            rd = list(csv.reader(open(curves)))
            hdr = rd[0]; step = max(1, (len(rd) - 1) // 250)
            sel = rd[1::step]
            if sel[-1] is not rd[-1]:
                sel.append(rd[-1])
            dash["equity"] = dict(dates=[r[0] for r in sel], series={h: [float(r[k]) for r in sel] for k, h in enumerate(hdr) if k > 0})
            break
    try:
        import method_live
        method_live.attach(dash, dates, P, offline="--offline" in sys.argv)
    except Exception as ex:
        dash["methods_error"] = str(ex)[:120]
    json.dump(dash, open(os.path.join(OUT, "dashboard.json"), "w"), separators=(",", ":"))


if __name__ == "__main__":
    main()
