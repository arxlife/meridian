"""Multi-asset news and sentiment analysis engine with negation handling and time decay."""

from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from meridian.db import Database
from meridian.models import NewsItem, SentimentSummary

POSITIVE_LEXICON: dict[str, float] = {
    "beat": 0.72,
    "beats": 0.72,
    "bullish": 0.85,
    "surge": 0.80,
    "surges": 0.80,
    "rally": 0.75,
    "rallies": 0.75,
    "breakout": 0.70,
    "outperform": 0.72,
    "upgrade": 0.74,
    "upgraded": 0.74,
    "growth": 0.55,
    "expansion": 0.60,
    "strong": 0.58,
    "record": 0.62,
    "approval": 0.78,
    "approved": 0.78,
    "inflow": 0.65,
    "inflows": 0.65,
    "accumulation": 0.60,
    "dovish": 0.68,
    "easing": 0.64,
    "cut": 0.35,
    "upside": 0.65,
    "profit": 0.50,
    "momentum": 0.45,
    "acceleration": 0.58,
    "resilient": 0.52,
    "gain": 0.50,
    "gains": 0.50,
}

NEGATIVE_LEXICON: dict[str, float] = {
    "miss": -0.75,
    "misses": -0.75,
    "missed": -0.75,
    "bearish": -0.85,
    "crash": -0.95,
    "plunge": -0.90,
    "plunges": -0.90,
    "selloff": -0.82,
    "slump": -0.75,
    "downgrade": -0.78,
    "downgraded": -0.78,
    "recession": -0.85,
    "hawkish": -0.66,
    "tightening": -0.60,
    "hike": -0.45,
    "outflow": -0.68,
    "outflows": -0.68,
    "liquidation": -0.88,
    "liquidations": -0.88,
    "ban": -0.82,
    "lawsuit": -0.72,
    "investigation": -0.68,
    "hack": -0.92,
    "breach": -0.86,
    "default": -0.90,
    "collapse": -0.92,
    "weak": -0.62,
    "weakness": -0.62,
    "drop": -0.55,
    "drops": -0.55,
    "fear": -0.65,
    "risk": -0.35,
    "downside": -0.65,
    "warning": -0.68,
    "cut": -0.25,
    "decline": -0.60,
    "inflation": -0.42,
    "volatility": -0.30,
    "fail": -0.70,
    "fails": -0.70,
}

NEGATIONS: set[str] = {"not", "no", "never", "neither", "nor", "without", "unlikely", "fails", "failed", "cannot", "cant", "doesn't", "don't", "isn't"}
INTENSIFIERS: dict[str, float] = {"very": 1.25, "strongly": 1.35, "sharply": 1.35, "significantly": 1.30, "massive": 1.40, "severely": 1.40, "slightly": 0.65, "modestly": 0.70}

SYMBOL_ALIASES: dict[str, list[str]] = {
    "SPY": ["SPY", "S&P 500", "S&P", "SP500", "FED", "FOMC", "TREASURY", "CPI", "PAYROLLS"],
    "QQQ": ["QQQ", "NASDAQ", "NDX", "TECH"],
    "AAPL": ["AAPL", "APPLE", "IPHONE"],
    "NVDA": ["NVDA", "NVIDIA", "CUDA", "BLACKWELL", "AI CHIPS"],
    "MSFT": ["MSFT", "MICROSOFT", "AZURE"],
    "BTC-USD": ["BTC-USD", "BTC", "BITCOIN"],
    "ETH-USD": ["ETH-USD", "ETH", "ETHEREUM"],
    "SOL-USD": ["SOL-USD", "SOL", "SOLANA"],
    "ES": ["ES", "E-MINI", "EMINI", "S&P FUTURES"],
    "NQ": ["NQ", "NASDAQ FUTURES", "NQ100"],
    "GC": ["GC", "GOLD", "BULLION", "XAU"],
    "CL": ["CL", "CRUDE", "WTI", "OIL", "OPEC"],
    "EUR-USD": ["EUR-USD", "EURUSD", "EURO", "ECB"],
}

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "macro": ("fed", "fomc", "cpi", "inflation", "payroll", "gdp", "treasury", "rates", "ecb", "central bank"),
    "earnings": ("earnings", "revenue", "guidance", "eps", "quarter", "margin", "beat", "miss"),
    "regulatory": ("sec", "cftc", "regulator", "approval", "etf", "lawsuit", "antitrust", "ban"),
    "crypto": ("bitcoin", "btc", "ethereum", "eth", "solana", "sol", "defi", "stablecoin", "on-chain"),
    "commodities": ("oil", "crude", "wti", "opec", "gold", "bullion", "inventory", "barrel"),
}


def _classify_category(text_lower: str) -> str:
    for cat, kws in CATEGORY_KEYWORDS.items():
        if any(k in text_lower for k in kws):
            return cat
    return "market"


def extract_symbols(text: str) -> list[str]:
    up = text.upper()
    found: list[str] = []
    for sym, aliases in SYMBOL_ALIASES.items():
        for alias in aliases:
            pattern = rf"(?<![A-Z0-9\-]){re.escape(alias)}(?![A-Z0-9\-])"
            if re.search(pattern, up):
                if sym not in found:
                    found.append(sym)
                break
    return found or ["SPY"]


def score_text(text: str) -> tuple[float, str, float]:
    """Score financial text in [-1.0, 1.0] with negation window & intensifier handling."""
    tokens = re.findall(r"[a-z0-9']+|-", text.lower())
    if not tokens:
        return 0.0, "neutral", 0.3

    weighted_sum = 0.0
    hits = 0
    for idx, tok in enumerate(tokens):
        base = POSITIVE_LEXICON.get(tok)
        if base is None:
            base = NEGATIVE_LEXICON.get(tok)
        if base is None:
            continue

        window = tokens[max(0, idx - 3) : idx]
        negated = any(w in NEGATIONS for w in window)
        mult = 1.0
        for w in window:
            if w in INTENSIFIERS:
                mult *= INTENSIFIERS[w]

        val = base * mult
        if negated:
            val = -val * 0.85

        weighted_sum += val
        hits += 1

    if hits == 0:
        return 0.0, "neutral", 0.35

    raw = weighted_sum / math.sqrt(hits)
    score = round(math.tanh(raw), 4)
    if score >= 0.15:
        label = "bullish"
    elif score <= -0.15:
        label = "bearish"
    else:
        label = "neutral"
    conf = round(min(0.95, 0.45 + min(hits, 5) * 0.10), 4)
    return score, label, conf


class SentimentEngine:
    """Ingests, scores, persists, and time-decays multi-asset financial news."""

    def __init__(self, db: Optional[Database] = None, half_life_hours: float = 12.0) -> None:
        self.db = db
        self.half_life_hours = half_life_hours
        self._memory_items: list[NewsItem] = []
        self._seed_initial_feed()

    def _seed_initial_feed(self) -> None:
        existing = self.db.list_news_items(limit=5) if self.db else self._memory_items
        if existing:
            return
        now = datetime.now(timezone.utc)
        seeds = [
            (
                "Institutional ETF inflows surge as Bitcoin holds breakout above range",
                "Spot digital asset desks report strong accumulation and steady funding rates.",
                "meridian-wire",
                ["BTC-USD", "ETH-USD"],
                now - timedelta(minutes=25),
            ),
            (
                "Nvidia data-center demand beats guidance on Blackwell AI chip ramp",
                "Hyperscaler capex expansion supports strong revenue momentum across Nasdaq tech.",
                "meridian-wire",
                ["NVDA", "QQQ"],
                now - timedelta(minutes=55),
            ),
            (
                "FOMC minutes signal balanced policy path as core inflation cools modestly",
                "Equities and E-mini S&P futures steady while Treasury yields ease slightly.",
                "meridian-macro",
                ["SPY", "ES", "GC"],
                now - timedelta(hours=2),
            ),
            (
                "Crude oil slips on higher inventory build and softer refinery demand",
                "WTI futures face modest downside pressure ahead of OPEC supply review.",
                "meridian-commodities",
                ["CL"],
                now - timedelta(hours=3),
            ),
            (
                "Apple and Microsoft maintain resilient enterprise cloud and services growth",
                "Analysts reiterate overweight ratings on strong free cash flow generation.",
                "meridian-equities",
                ["AAPL", "MSFT", "QQQ"],
                now - timedelta(hours=4),
            ),
        ]
        for headline, body, src, syms, ts in seeds:
            self.ingest_item(
                headline=headline,
                body=body,
                source=src,
                symbols=syms,
                published_at=ts.isoformat(),
            )

    def ingest_item(
        self,
        headline: str,
        body: str = "",
        source: str = "meridian-feed",
        symbols: Optional[list[str]] = None,
        published_at: Optional[str] = None,
    ) -> NewsItem:
        full_text = f"{headline}. {body}".strip()
        score, label, conf = score_text(full_text)
        extracted = [s.upper() for s in symbols] if symbols else extract_symbols(full_text)
        cat = _classify_category(full_text.lower())
        pub_ts = published_at or datetime.now(timezone.utc).isoformat()
        item = NewsItem(
            news_id=f"news-{uuid.uuid4().hex[:12]}",
            headline=headline.strip(),
            body=body.strip(),
            source=source.strip(),
            category=cat,
            symbols=extracted,
            sentiment_score=score,
            sentiment_label=label,
            confidence=conf,
            published_at=pub_ts,
        )
        if self.db:
            self.db.save_news_item(item)
        else:
            self._memory_items.insert(0, item)
            self._memory_items = self._memory_items[:200]
        return item

    def list_items(self, symbol: Optional[str] = None, limit: int = 50) -> list[NewsItem]:
        if self.db:
            return self.db.list_news_items(symbol=symbol, limit=limit)
        items = self._memory_items
        if symbol:
            up = symbol.upper()
            items = [i for i in items if up in [s.upper() for s in i.symbols]]
        return items[:limit]

    def get_symbol_sentiment(self, symbol: str, now: Optional[datetime] = None) -> float:
        items = self.list_items(symbol=symbol, limit=100)
        if not items:
            return 0.0
        ref_time = now or datetime.now(timezone.utc)
        weighted_num = 0.0
        weighted_den = 0.0
        for item in items:
            try:
                pub = datetime.fromisoformat(item.published_at.replace("Z", "+00:00"))
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=timezone.utc)
            except ValueError:
                pub = ref_time
            age_hours = max(0.0, (ref_time - pub).total_seconds() / 3600.0)
            decay = math.exp(-math.log(2.0) * age_hours / max(0.1, self.half_life_hours))
            weight = decay * max(0.1, item.confidence)
            weighted_num += item.sentiment_score * weight
            weighted_den += weight
        if weighted_den <= 1e-12:
            return 0.0
        return round(max(-1.0, min(1.0, weighted_num / weighted_den)), 4)

    def summary(self, symbols: Optional[list[str]] = None) -> SentimentSummary:
        now = datetime.now(timezone.utc)
        items = self.list_items(limit=150)
        all_syms = set(symbols or [])
        for it in items:
            for s in it.symbols:
                all_syms.add(s.upper())

        symbol_scores: dict[str, float] = {}
        for sym in sorted(all_syms):
            symbol_scores[sym] = self.get_symbol_sentiment(sym, now=now)

        if items:
            global_score = round(sum(i.sentiment_score for i in items[:30]) / min(len(items), 30), 4)
        else:
            global_score = 0.0

        label = "bullish" if global_score >= 0.15 else ("bearish" if global_score <= -0.15 else "neutral")
        return SentimentSummary(
            global_score=global_score,
            global_label=label,
            item_count=len(items),
            symbol_scores=symbol_scores,
            updated_at=now.isoformat(),
        )

    async def fetch_rss_feeds(self, feed_urls: list[str], timeout: float = 4.0) -> list[NewsItem]:
        """Optional best-effort async RSS/Atom news fetcher (never fails offline)."""
        ingested: list[NewsItem] = []
        async with httpx.AsyncClient(timeout=timeout) as client:
            for url in feed_urls:
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        continue
                    root = ET.fromstring(resp.text)
                    for elem in root.findall(".//item")[:5]:
                        title = (elem.findtext("title") or "").strip()
                        desc = (elem.findtext("description") or "").strip()
                        if title:
                            ingested.append(self.ingest_item(title, desc, source=url))
                except Exception:
                    continue
        return ingested
