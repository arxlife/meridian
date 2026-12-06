"""Multi-asset news and sentiment analysis engine with negation handling and time decay."""

from __future__ import annotations

import html
import math
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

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

_KNOWN_CRYPTO_BASES: set[str] = {"BTC", "ETH", "SOL", "AVAX", "DOGE", "XRP", "LINK", "ADA"}


def normalize_headline(headline: str) -> str:
    """Normalize headline text for robust deduplication across feeds."""
    collapsed = re.sub(r"\s+", " ", (headline or "").strip().lower())
    stripped = re.sub(r"[^\w\s]", "", collapsed).strip()
    return stripped or collapsed


def _clean_feed_text(raw: str) -> str:
    txt = html.unescape(raw or "")
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt)
    return txt.strip()


def _parse_feed_timestamp(raw: Optional[str]) -> Optional[str]:
    val = (raw or "").strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _normalize_feed_symbol(raw: str) -> str:
    up = str(raw or "").strip().upper().replace("/", "-")
    if not up:
        return ""
    if "-" not in up and up.endswith("USD") and len(up) >= 6:
        base = up[:-3]
        if base in _KNOWN_CRYPTO_BASES:
            return f"{base}-USD"
    return up


def _classify_category(text_lower: str) -> str:
    for cat, kws in CATEGORY_KEYWORDS.items():
        if any(k in text_lower for k in kws):
            return cat
    return "market"


def extract_symbols(text: str, extra_symbols: Optional[dict[str, list[str]]] = None) -> list[str]:
    up = text.upper()
    combined: dict[str, list[str]] = {sym: list(aliases) for sym, aliases in SYMBOL_ALIASES.items()}
    if extra_symbols:
        for sym, aliases in extra_symbols.items():
            key = str(sym or "").strip().upper()
            if not key:
                continue
            merged = combined.setdefault(key, [])
            for alias in aliases:
                alias_up = str(alias or "").strip().upper()
                if alias_up and alias_up not in merged:
                    merged.append(alias_up)

    found: list[str] = []
    for sym, aliases in combined.items():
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
        self._extra_symbols: dict[str, list[str]] = {}
        self._seed_initial_feed()

    def register_symbols(self, symbols: list[str]) -> None:
        """Register dynamic ticker symbols and aliases for headline symbol extraction."""
        for raw in symbols:
            sym = str(raw or "").strip().upper()
            if not sym:
                continue
            aliases: list[str] = list(self._extra_symbols.get(sym, []))
            if sym not in aliases:
                aliases.append(sym)
            if sym.endswith("-USD"):
                base = sym[:-4].strip()
                if base and base != "USD" and len(base) >= 2 and base not in aliases:
                    aliases.append(base)
            elif "/" in sym:
                dash = sym.replace("/", "-")
                base = sym.split("/", 1)[0].strip()
                for cand in (dash, base):
                    if cand and cand != "USD" and len(cand) >= 2 and cand not in aliases:
                        aliases.append(cand)
            self._extra_symbols[sym] = aliases

    def _find_duplicate(
        self,
        headline: str,
        news_id: Optional[str] = None,
        limit: int = 150,
    ) -> Optional[NewsItem]:
        norm = normalize_headline(headline)
        recent = self.list_items(limit=limit)
        for existing in recent:
            if news_id and existing.news_id == news_id:
                return existing
            if norm and normalize_headline(existing.headline) == norm:
                return existing
        return None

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
        news_id: Optional[str] = None,
        dedupe: bool = False,
    ) -> NewsItem:
        if dedupe:
            existing = self._find_duplicate(headline=headline, news_id=news_id, limit=150)
            if existing is not None:
                return existing

        full_text = f"{headline}. {body}".strip()
        score, label, conf = score_text(full_text)
        extracted = (
            [s.upper() for s in symbols]
            if symbols
            else extract_symbols(full_text, extra_symbols=self._extra_symbols)
        )
        cat = _classify_category(full_text.lower())
        pub_ts = published_at or datetime.now(timezone.utc).isoformat()
        item = NewsItem(
            news_id=news_id or f"news-{uuid.uuid4().hex[:12]}",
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

    @staticmethod
    def _parse_xml_feed(xml_text: str) -> list[tuple[str, str, Optional[str]]]:
        root = ET.fromstring(xml_text)
        out: list[tuple[str, str, Optional[str]]] = []

        # Standard RSS 2.0 <item>
        items = root.findall(".//item")
        if items:
            for elem in items:
                title = _clean_feed_text(elem.findtext("title") or "")
                desc = _clean_feed_text(elem.findtext("description") or "")
                pub_at = _parse_feed_timestamp(elem.findtext("pubDate"))
                if title:
                    out.append((title, desc, pub_at))
            return out

        # Atom <entry> (with or without namespace)
        for elem in root.iter():
            tag = elem.tag.split("}", 1)[-1].lower()
            if tag != "entry":
                continue
            title = ""
            desc = ""
            pub_raw: Optional[str] = None
            for child in elem:
                ctag = child.tag.split("}", 1)[-1].lower()
                text = child.text or ""
                if ctag == "title" and not title:
                    title = _clean_feed_text(text)
                elif ctag in {"summary", "content"} and not desc:
                    desc = _clean_feed_text(text)
                elif ctag in {"published", "updated"} and not pub_raw:
                    pub_raw = text
            if title:
                out.append((title, desc, _parse_feed_timestamp(pub_raw)))
        return out

    async def fetch_rss_feeds(self, feed_urls: list[str], timeout: float = 4.0) -> list[NewsItem]:
        """Optional best-effort async RSS/Atom news fetcher (never fails offline)."""
        ingested: list[NewsItem] = []
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "MeridianTrading/1.0"},
        ) as client:
            for url in feed_urls:
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        continue
                    for title, desc, pub_at in self._parse_xml_feed(resp.text)[:5]:
                        ingested.append(self.ingest_item(title, desc, source=url, published_at=pub_at, dedupe=True))
                except Exception:
                    continue
        return ingested

    async def ingest_live_news(
        self,
        symbols: Optional[list[str]] = None,
        adapters: Optional[Any] = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        """Best-effort live news ingestion from Alpaca News API, Yahoo Finance RSS, and CoinDesk RSS."""
        if symbols:
            self.register_symbols(symbols)

        req_syms = [
            str(s).strip().upper()
            for s in (symbols or list(SYMBOL_ALIASES.keys()))
            if str(s).strip()
        ]
        known_ids: set[str] = {it.news_id for it in self.list_items(limit=200)}
        ingested_count = 0
        sources_used: list[str] = []

        def _record(
            headline: str,
            body: str = "",
            source: str = "live-news",
            syms: Optional[list[str]] = None,
            pub_at: Optional[str] = None,
            nid: Optional[str] = None,
        ) -> None:
            nonlocal ingested_count
            clean_h = _clean_feed_text(headline)
            if not clean_h:
                return
            clean_b = _clean_feed_text(body)
            item = self.ingest_item(
                headline=clean_h,
                body=clean_b,
                source=source,
                symbols=syms,
                published_at=pub_at,
                news_id=nid,
                dedupe=True,
            )
            if item.news_id not in known_ids:
                known_ids.add(item.news_id)
                ingested_count += 1

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "MeridianTrading/1.0"},
        ) as client:
            # 1) Alpaca News API (if configured)
            alpaca = None
            if adapters is not None:
                try:
                    alpaca = adapters.get("alpaca")
                except Exception:
                    alpaca = None
            if alpaca is not None and hasattr(alpaca, "is_configured") and alpaca.is_configured():
                try:
                    headers = (
                        dict(alpaca._headers())
                        if hasattr(alpaca, "_headers")
                        else {
                            "APCA-API-KEY-ID": getattr(alpaca, "api_key", ""),
                            "APCA-API-SECRET-KEY": getattr(alpaca, "api_secret", ""),
                        }
                    )
                    apca_syms = [
                        s.replace("-USD", "USD")
                        for s in req_syms
                        if len(s) <= 10 and s not in {"ES", "NQ", "GC", "CL", "MES", "MNQ", "EUR-USD"}
                    ][:10]
                    params: dict[str, Any] = {"limit": 25, "sort": "desc"}
                    if apca_syms:
                        params["symbols"] = ",".join(apca_syms)
                    resp = await client.get(
                        "https://data.alpaca.markets/v1beta1/news",
                        headers=headers,
                        params=params,
                    )
                    if resp.status_code == 200:
                        payload = resp.json()
                        articles = payload.get("news", []) if isinstance(payload, dict) else []
                        for art in articles:
                            if not isinstance(art, dict):
                                continue
                            hl = str(art.get("headline") or "").strip()
                            if not hl:
                                continue
                            body_txt = str(art.get("summary") or art.get("content") or "")
                            art_src = str(art.get("source") or "alpaca").strip()
                            raw_syms = art.get("symbols") or []
                            norm_syms = [
                                _normalize_feed_symbol(s)
                                for s in raw_syms
                                if _normalize_feed_symbol(s)
                            ] or None
                            art_id = art.get("id")
                            nid = f"alpaca-{art_id}" if art_id is not None else None
                            pub_at = _parse_feed_timestamp(art.get("created_at") or art.get("updated_at"))
                            _record(
                                headline=hl,
                                body=body_txt,
                                source=f"alpaca:{art_src}" if art_src != "alpaca" else "alpaca",
                                syms=norm_syms,
                                pub_at=pub_at,
                                nid=nid,
                            )
                        sources_used.append("alpaca")
                except Exception:
                    pass

            # 2) Yahoo Finance ticker RSS (top equity / crypto symbols)
            yahoo_syms = [
                s
                for s in req_syms
                if len(s) <= 10 and s not in {"ES", "NQ", "GC", "CL", "MES", "MNQ", "RTY", "YM", "EUR-USD"}
            ][:8]
            if not yahoo_syms:
                yahoo_syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "BTC-USD"]
            yahoo_url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={','.join(yahoo_syms)}&region=US&lang=en-US"
            try:
                resp = await client.get(yahoo_url)
                if resp.status_code == 200 and resp.text:
                    for title, desc, pub_at in self._parse_xml_feed(resp.text)[:20]:
                        _record(
                            headline=title,
                            body=desc,
                            source="yahoo-finance-rss",
                            syms=None,
                            pub_at=pub_at,
                        )
                    sources_used.append("yahoo_rss")
            except Exception:
                pass

            # 3) CoinDesk RSS
            coindesk_url = "https://www.coindesk.com/arc/outboundfeeds/rss/"
            try:
                resp = await client.get(coindesk_url)
                if resp.status_code == 200 and resp.text:
                    for title, desc, pub_at in self._parse_xml_feed(resp.text)[:15]:
                        _record(
                            headline=title,
                            body=desc,
                            source="coindesk-rss",
                            syms=None,
                            pub_at=pub_at,
                        )
                    sources_used.append("coindesk_rss")
            except Exception:
                pass

        return {
            "ingested": ingested_count,
            "sources": sources_used,
            "total_items": len(self.list_items(limit=200)),
        }
