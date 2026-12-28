#!/usr/bin/env python3
"""News tone module (optional, switchable). Standard library only, so it runs on the Pi Zero.

Reads the latest headlines for each stock from David's Cloudflare Worker (/s/news) and gives each
stock a simple tone from headline words: positive words minus negative words.
Headlines that do not mention the company are ignored.
There is no history of past headlines, so this tone has NOT been backtested. It is shown for
information only and never changes the buy/sell calls."""
import json, re, time, urllib.request

WORKER = "https://atalaya-data.djancom.workers.dev"
ENABLED = True   # set False to switch the news block off

NAMES = {
    "TSM": ["tsmc", "taiwan semiconductor"], "AAPL": ["apple"], "GOOGL": ["alphabet", "google"],
    "MSFT": ["microsoft"], "NVDA": ["nvidia"], "AMZN": ["amazon"], "AVGO": ["broadcom"],
    "META": ["meta"], "TSLA": ["tesla"], "MU": ["micron"], "AMD": ["amd"], "CSCO": ["cisco"],
    "ASML": ["asml"], "PLTR": ["palantir"], "PANW": ["palo alto"], "ORCL": ["oracle"],
    "INTC": ["intel"], "ANET": ["arista"], "IBM": ["ibm"], "TXN": ["texas instruments"],
}
POSITIVE = ["beat", "beats", "surge", "surges", "soar", "soars", "jump", "jumps", "rally", "rallies", "record",
            "upgrade", "upgraded", "raises", "raised", "outperform", "strong", "growth", "wins", "win", "deal",
            "approval", "approved", "buyback", "bullish", "tops", "gain", "gains", "climbs", "rises", "boost"]
NEGATIVE = ["miss", "misses", "fall", "falls", "drop", "drops", "plunge", "plunges", "slump", "sink", "sinks",
            "downgrade", "downgraded", "cuts", "cut", "warning", "warns", "probe", "lawsuit", "ban", "curbs",
            "tariff", "tariffs", "weak", "bearish", "slip", "slips", "tumble", "tumbles", "loss", "losses",
            "decline", "declines", "bad news", "risk", "risks"]


def _words(text, words):
    t = " " + re.sub(r"[^a-z0-9 ]", " ", text.lower()) + " "
    return sum(1 for w in words if " " + w + " " in t)


def mentions(ticker, title):
    t = title.lower()
    if re.search(r"\b" + ticker.lower() + r"\b", t):
        return True
    return any(n in t for n in NAMES.get(ticker, []))


def tone_of(title):
    return _words(title, POSITIVE) - _words(title, NEGATIVE)


def fetch_news(ticker, timeout=20):
    req = urllib.request.Request(WORKER + "/s/news?t=" + ticker, headers={"User-Agent": "tech-engine/0.3"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("items", [])


def score_items(ticker, items, max_age_h=72, now=None):
    now = now or time.time()
    kept = []
    for it in items:
        title = it.get("title") or ""
        if not mentions(ticker, title):
            continue
        if it.get("ts") and now - it["ts"] > max_age_h * 3600:
            continue
        kept.append(dict(title=title, ts=it.get("ts"), tone=tone_of(title)))
    score = sum(k["tone"] for k in kept)
    label = "no company headlines" if not kept else ("positive" if score > 0 else "negative" if score < 0 else "mixed or neutral")
    return dict(ticker=ticker, headlines=len(kept), score=score, label=label,
                examples=[k["title"] for k in sorted(kept, key=lambda k: -abs(k["tone"]))[:2]])


def live_tones(tickers, cached=None):
    """Returns {ticker: tone dict}. Uses cached items if given (offline)."""
    out = {}
    if not ENABLED:
        return out
    for t in tickers:
        try:
            items = cached[t] if cached is not None else fetch_news(t)
            out[t] = score_items(t, items)
        except Exception as ex:
            out[t] = dict(ticker=t, headlines=0, score=0, label="news unavailable", examples=[], error=str(ex)[:80])
    return out
