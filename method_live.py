#!/usr/bin/env python3
"""Watch-only notes for the three Nvidia-style tests, standard library only (runs on the Pi Zero).

Adds to dashboard.json:
  methods   - the saved test results (results/method_tests.json, made on the box)
  watch     - today's picture: down-day streaks, big up days, peer laggards, and news tone
None of this changes the weekly buy/sell calls, because none of the three ideas passed the later test period."""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
GROUPS = {
    "Chips": "TSM NVDA AVGO MU AMD ASML INTC TXN".split(),
    "Software and networking": "MSFT ORCL PANW PLTR CSCO ANET IBM".split(),
    "Big platforms and Tesla": "AAPL GOOGL AMZN META TSLA".split(),
}


def _load(path, default):
    try:
        return json.load(open(path))
    except Exception:
        return default


def streak(c, k=None):
    n = 0
    k = len(c) - 1 if k is None else k
    while k >= 1 and c[k] is not None and c[k - 1] is not None and c[k] < c[k - 1]:
        n += 1
        k -= 1
    return n


def watch(dates, P, news=None, skip_last=False):
    i = len(dates) - 1 - (1 if skip_last and len(dates) > 2 else 0)
    rows = []
    day_ret = {}
    for t, s in P.items():
        c = s["close"]
        if c[i] is None or c[i - 1] in (None, 0):
            continue
        day_ret[t] = c[i] / c[i - 1] - 1
    group_ret = {}
    for g, cols in GROUPS.items():
        vals = [day_ret[t] for t in cols if t in day_ret]
        group_ret[g] = sum(vals) / len(vals) if vals else None
    for t, s in P.items():
        c = s["close"]
        if t not in day_ret:
            continue
        st = streak(c, i)
        fall = None
        if st:
            fall = c[i] / c[i - st] - 1
        g = next((g for g, cols in GROUPS.items() if t in cols), None)
        notes = []
        if st >= 1:
            notes.append("Down %d day%s in a row (%+.1f%%)" % (st, "" if st == 1 else "s", fall * 100) if st > 1 else "Down on the day (%+.1f%%)" % (fall * 100))
        if day_ret[t] >= 0.05:
            notes.append("Big up day (%+.1f%%)" % (day_ret[t] * 100))
        if g and group_ret[g] is not None and group_ret[g] >= 0.02 and day_ret[t] < 0.005:
            notes.append("Group rose %+.1f%% but this stock did not follow" % (group_ret[g] * 100))
        nt = (news or {}).get(t)
        rows.append(dict(ticker=t, day_pct=round(day_ret[t] * 100, 1), down_streak=st,
                         streak_pct=None if fall is None else round(fall * 100, 1), group=g,
                         notes=notes, news_label=(nt or {}).get("label"), news_score=(nt or {}).get("score"),
                         news_count=(nt or {}).get("headlines"), news_examples=(nt or {}).get("examples", [])))
    rows.sort(key=lambda r: (-r["down_streak"], r["day_pct"]))
    return dict(date=dates[i], partial_today=bool(skip_last), rows=rows,
                groups={g: None if v is None else round(v * 100, 1) for g, v in group_ret.items()})


def attach(dash, dates, P, offline=False):
    mt = _load(os.path.join(HERE, "results", "method_tests.json"), None)
    if mt:
        dash["methods"] = mt
    news = {}
    try:
        import news_tone
        cache_fp = os.path.join(HERE, "data", "news_live.json")
        if news_tone.ENABLED:
            if offline:
                news = news_tone.live_tones(list(P), cached=_load(cache_fp, {}))
            else:
                items = {}
                for t in P:
                    try:
                        items[t] = news_tone.fetch_news(t)
                    except Exception:
                        items[t] = []
                json.dump(items, open(cache_fp, "w"))
                news = news_tone.live_tones(list(P), cached=items)
    except Exception:
        news = {}
    try:
        import datetime as dt
        from zoneinfo import ZoneInfo
        now = dt.datetime.now(ZoneInfo("America/New_York"))
        # today's daily bar is unfinished until the US close (16:00 New York)
        skip = dates[-1] == now.date().isoformat() and (now.hour, now.minute) < (16, 15)
        dash["watch"] = watch(dates, P, news, skip_last=skip)
    except Exception as ex:
        dash["watch"] = dict(error=str(ex)[:120], rows=[])
    return dash
