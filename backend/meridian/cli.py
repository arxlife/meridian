"""Meridian CLI tool (`meridian-cli`) supporting offline quant/lab commands and live API control."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
from typing import Any, Optional

import httpx

from meridian.market_data import MarketDataHub
from meridian.models import OptionType
from meridian.quant.black_scholes import generate_option_chain, implied_volatility, price_and_greeks
from meridian.strategies.implementations import StrategyRegistry
from meridian.lab.walk_forward import WalkForwardLab


def _print_out(data: Any, as_json: bool = False) -> None:
    if as_json or not isinstance(data, str):
        print(json.dumps(data, indent=2, default=str))
    else:
        print(data)


def _api_call(
    api_url: str,
    method: str,
    path: str,
    payload: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
) -> Any:
    url = f"{api_url.rstrip('/')}{path}"
    try:
        with httpx.Client(timeout=15.0) as client:
            r = client.request(method, url, json=payload, headers=headers)
            if r.status_code >= 400:
                try:
                    detail = r.json()
                except Exception:
                    detail = r.text
                print(json.dumps({"error": f"HTTP {r.status_code}", "detail": detail}, indent=2), file=sys.stderr)
                sys.exit(1)
            return r.json()
    except httpx.RequestError as exc:
        print(
            json.dumps({"error": "Meridian API unreachable", "url": url, "detail": str(exc)}, indent=2),
            file=sys.stderr,
        )
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="meridian-cli", description="Meridian Autonomous Trading System CLI")
    parser.add_argument(
        "--api-url",
        default=os.getenv("MERIDIAN_API_URL", "http://127.0.0.1:8000"),
        help="Meridian FastAPI base URL (default: http://127.0.0.1:8000)",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    # status
    sub.add_parser("status", help="Show live engine status")

    # engine
    eng = sub.add_parser("engine", help="Control autonomous trading loop")
    eng_sub = eng.add_subparsers(dest="engine_cmd", required=True)
    eng_sub.add_parser("start", help="Enable autonomous trading loop")
    eng_sub.add_parser("stop", help="Pause autonomous trading loop")
    eng_sub.add_parser("step", help="Advance engine by one market & risk tick")
    ks = eng_sub.add_parser("kill-switch", help="Activate or reset kill switch")
    ks.add_argument("--reset", action="store_true", help="Reset kill switch instead of activating")
    ks.add_argument("--reason", default="CLI kill switch", help="Kill switch reason")

    # strategies
    strat = sub.add_parser("strategies", help="Inspect and toggle strategies")
    strat_sub = strat.add_subparsers(dest="strat_cmd", required=True)
    sl = strat_sub.add_parser("list", help="List all 6 strategies")
    sl.add_argument("--live", action="store_true", help="Query live API instead of local registry")
    st = strat_sub.add_parser("toggle", help="Enable or disable a strategy")
    st.add_argument("strategy_id")
    st.add_argument("--enable", action="store_true")
    st.add_argument("--disable", action="store_true")
    strat_sub.add_parser("signals", help="List recent strategy signals")

    # lab
    lab = sub.add_parser("lab", help="Walk-forward OOS optimization lab")
    lab_sub = lab.add_subparsers(dest="lab_cmd", required=True)
    lrun = lab_sub.add_parser("run", help="Run walk-forward OOS optimization")
    lrun.add_argument("--strategy", required=True, dest="strategy_id")
    lrun.add_argument("--symbol", default="SPY")
    lrun.add_argument("--folds", type=int, default=4)
    lrun.add_argument("--train-ratio", type=float, default=0.7)
    lrun.add_argument("--embargo", type=int, default=2)
    lrun.add_argument("--auto-promote", action="store_true")
    lrun.add_argument("--local", action="store_true", help="Run offline locally without hitting API server")
    lab_sub.add_parser("runs", help="List walk-forward runs")
    lprom = lab_sub.add_parser("promote", help="Promote a lab run champion")
    lprom.add_argument("run_id")

    # greeks
    grk = sub.add_parser("greeks", help="Black-Scholes-Merton pricing, Greeks, IV, and chains")
    grk_sub = grk.add_subparsers(dest="greeks_cmd", required=True)
    gp = grk_sub.add_parser("price", help="Price option and compute Greeks")
    gp.add_argument("--spot", type=float, required=True)
    gp.add_argument("--strike", type=float, required=True)
    gp.add_argument("--dte", type=float, required=True)
    gp.add_argument("--rate", type=float, default=0.045)
    gp.add_argument("--vol", type=float, required=True)
    gp.add_argument("--div", type=float, default=0.0)
    gp.add_argument("--type", dest="option_type", choices=["call", "put"], default="call")

    giv = grk_sub.add_parser("iv", help="Solve implied volatility from market option price")
    giv.add_argument("--price", type=float, required=True, dest="market_price")
    giv.add_argument("--spot", type=float, required=True)
    giv.add_argument("--strike", type=float, required=True)
    giv.add_argument("--dte", type=float, required=True)
    giv.add_argument("--rate", type=float, default=0.045)
    giv.add_argument("--div", type=float, default=0.0)
    giv.add_argument("--type", dest="option_type", choices=["call", "put"], default="call")

    gch = grk_sub.add_parser("chain", help="Generate option chain with skew")
    gch.add_argument("--spot", type=float, required=True)
    gch.add_argument("--dte", type=float, default=30.0)
    gch.add_argument("--rate", type=float, default=0.045)
    gch.add_argument("--vol", type=float, default=0.25)

    # order
    ord_p = sub.add_parser("order", help="Submit, list, or cancel orders")
    ord_sub = ord_p.add_subparsers(dest="order_cmd", required=True)
    op = ord_sub.add_parser("place", help="Place order")
    op.add_argument("--symbol", required=True)
    op.add_argument("--side", choices=["buy", "sell"], required=True)
    op.add_argument("--qty", type=float, default=None)
    op.add_argument("--type", dest="order_type", choices=["market", "limit", "stop"], default="market")
    op.add_argument("--limit-price", type=float, default=None)
    op.add_argument("--stop-price", type=float, default=None)
    op.add_argument("--broker", default=None)
    op.add_argument("--auto-size", action="store_true")
    ord_sub.add_parser("list", help="List portfolio & orders")
    oc = ord_sub.add_parser("cancel", help="Cancel order")
    oc.add_argument("order_id")

    # adapters
    adp = sub.add_parser("adapters", help="Manage execution broker adapters")
    adp_sub = adp.add_subparsers(dest="adp_cmd", required=True)
    adp_sub.add_parser("list", help="List all 7 broker adapters")
    ah = adp_sub.add_parser("health", help="Check adapter health")
    ah.add_argument("adapter_id")
    au = adp_sub.add_parser("use", help="Switch active default broker adapter")
    au.add_argument("adapter_id")

    # news
    nws = sub.add_parser("news", help="News & sentiment engine")
    nws_sub = nws.add_subparsers(dest="news_cmd", required=True)
    nws_sub.add_parser("list", help="List scored news items")
    nws_sub.add_parser("sentiment", help="Show aggregated per-symbol sentiment")
    ni = nws_sub.add_parser("ingest", help="Ingest and score a headline")
    ni.add_argument("--headline", required=True)
    ni.add_argument("--body", default="")
    ni.add_argument("--symbol", default=None)

    # ai
    ai = sub.add_parser("ai", help="AI & CLI harnesses")
    ai_sub = ai.add_subparsers(dest="ai_cmd", required=True)
    ai_sub.add_parser("list", help="List all 7 AI/CLI harnesses")
    aia = ai_sub.add_parser("ask", help="Send prompt to an AI/CLI harness")
    aia.add_argument("--harness", default=None)
    aia.add_argument("--prompt", required=True)
    aia.add_argument("--symbol", default=None)

    # webhook
    wh = sub.add_parser("webhook", help="TradingView webhook tools")
    wh_sub = wh.add_subparsers(dest="wh_cmd", required=True)
    wt = wh_sub.add_parser("test", help="Send a test TradingView webhook alert")
    wt.add_argument("--symbol", required=True)
    wt.add_argument("--action", required=True)
    wt.add_argument("--qty", type=float, default=None)
    wt.add_argument("--secret", default="")
    wh_sub.add_parser("events", help="List recent TradingView webhook events")

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    api = args.api_url

    if args.command == "status":
        _print_out(_api_call(api, "GET", "/api/status"), args.json)
        return 0

    if args.command == "engine":
        if args.engine_cmd == "start":
            _print_out(_api_call(api, "POST", "/api/engine/start"), args.json)
        elif args.engine_cmd == "stop":
            _print_out(_api_call(api, "POST", "/api/engine/stop"), args.json)
        elif args.engine_cmd == "step":
            _print_out(_api_call(api, "POST", "/api/engine/step"), args.json)
        elif args.engine_cmd == "kill-switch":
            _print_out(
                _api_call(api, "POST", "/api/engine/kill-switch", {"active": not args.reset, "reason": args.reason}),
                args.json,
            )
        return 0

    if args.command == "strategies":
        if args.strat_cmd == "list":
            if args.live:
                _print_out(_api_call(api, "GET", "/api/strategies"), args.json)
            else:
                reg = StrategyRegistry(db=None)
                _print_out([s.model_dump() for s in reg.list_strategies()], args.json)
        elif args.strat_cmd == "toggle":
            body = None
            if args.enable:
                body = {"enabled": True}
            elif args.disable:
                body = {"enabled": False}
            _print_out(_api_call(api, "POST", f"/api/strategies/{args.strategy_id}/toggle", body), args.json)
        elif args.strat_cmd == "signals":
            _print_out(_api_call(api, "GET", "/api/strategies/signals"), args.json)
        return 0

    if args.command == "lab":
        if args.lab_cmd == "run":
            if args.local:
                hub = MarketDataHub()
                reg = StrategyRegistry(db=None)
                lab = WalkForwardLab(registry=reg, db=None)
                bars = hub.get_bars(args.symbol, limit=340)
                bench = hub.get_pair_benchmark(args.symbol)
                ctx = {"benchmark_symbol": bench, "benchmark_bars": hub.get_bars(bench, 340)} if bench else None
                res = lab.run_walk_forward(
                    strategy_id=args.strategy_id,
                    symbol=args.symbol,
                    bars=bars,
                    n_folds=args.folds,
                    train_ratio=args.train_ratio,
                    embargo_bars=args.embargo,
                    auto_promote=args.auto_promote,
                    context=ctx,
                )
                _print_out(res.model_dump(), args.json)
            else:
                payload = {
                    "strategy_id": args.strategy_id,
                    "symbol": args.symbol,
                    "n_folds": args.folds,
                    "train_ratio": args.train_ratio,
                    "embargo_bars": args.embargo,
                    "auto_promote": args.auto_promote,
                }
                _print_out(_api_call(api, "POST", "/api/lab/run", payload), args.json)
        elif args.lab_cmd == "runs":
            _print_out(_api_call(api, "GET", "/api/lab/runs"), args.json)
        elif args.lab_cmd == "promote":
            _print_out(_api_call(api, "POST", f"/api/lab/runs/{args.run_id}/promote"), args.json)
        return 0

    if args.command == "greeks":
        if args.greeks_cmd == "price":
            res = price_and_greeks(
                spot=args.spot,
                strike=args.strike,
                time_to_expiry=args.dte / 365.0,
                rate=args.rate,
                volatility=args.vol,
                option_type=OptionType(args.option_type),
                dividend_yield=args.div,
            )
            _print_out(res.model_dump(), args.json)
        elif args.greeks_cmd == "iv":
            iv = implied_volatility(
                market_price=args.market_price,
                spot=args.spot,
                strike=args.strike,
                time_to_expiry=args.dte / 365.0,
                rate=args.rate,
                option_type=OptionType(args.option_type),
                dividend_yield=args.div,
            )
            _print_out({"implied_volatility": round(iv, 6)}, args.json)
        elif args.greeks_cmd == "chain":
            chain = generate_option_chain(spot=args.spot, dte_days=args.dte, rate=args.rate, base_vol=args.vol)
            _print_out(chain, args.json)
        return 0

    if args.command == "order":
        if args.order_cmd == "place":
            payload = {
                "symbol": args.symbol,
                "side": args.side,
                "qty": args.qty,
                "order_type": args.order_type,
                "limit_price": args.limit_price,
                "stop_price": args.stop_price,
                "broker": args.broker,
                "auto_size": args.auto_size or args.qty is None,
            }
            _print_out(_api_call(api, "POST", "/api/orders", payload), args.json)
        elif args.order_cmd == "list":
            _print_out(_api_call(api, "GET", "/api/portfolio"), args.json)
        elif args.order_cmd == "cancel":
            _print_out(_api_call(api, "DELETE", f"/api/orders/{args.order_id}"), args.json)
        return 0

    if args.command == "adapters":
        if args.adp_cmd == "list":
            _print_out(_api_call(api, "GET", "/api/adapters"), args.json)
        elif args.adp_cmd == "health":
            _print_out(_api_call(api, "GET", f"/api/adapters/{args.adapter_id}/health"), args.json)
        elif args.adp_cmd == "use":
            _print_out(_api_call(api, "POST", "/api/adapters/active", {"adapter_id": args.adapter_id}), args.json)
        return 0

    if args.command == "news":
        if args.news_cmd == "list":
            _print_out(_api_call(api, "GET", "/api/news"), args.json)
        elif args.news_cmd == "sentiment":
            _print_out(_api_call(api, "GET", "/api/news/sentiment"), args.json)
        elif args.news_cmd == "ingest":
            payload = {
                "headline": args.headline,
                "body": args.body,
                "symbols": [args.symbol] if args.symbol else None,
            }
            _print_out(_api_call(api, "POST", "/api/news/ingest", payload), args.json)
        return 0

    if args.command == "ai":
        if args.ai_cmd == "list":
            _print_out(_api_call(api, "GET", "/api/ai/harnesses"), args.json)
        elif args.ai_cmd == "ask":
            payload = {
                "harness_id": args.harness,
                "prompt": args.prompt,
                "symbol": args.symbol,
            }
            _print_out(_api_call(api, "POST", "/api/ai/complete", payload), args.json)
        return 0

    if args.command == "webhook":
        if args.wh_cmd == "events":
            _print_out(_api_call(api, "GET", "/api/webhooks/events"), args.json)
        elif args.wh_cmd == "test":
            payload = {
                "symbol": args.symbol,
                "action": args.action,
                **({"qty": args.qty} if args.qty is not None else {}),
            }
            raw = json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            if args.secret:
                sig = hmac.new(args.secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
                headers["X-Meridian-Signature"] = sig
            with httpx.Client(timeout=10.0) as client:
                r = client.post(f"{api.rstrip('/')}/api/webhooks/tradingview", content=raw, headers=headers)
                _print_out(r.json(), args.json)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
