"""Steady Perp Momentum — live bot for predicted-perps-week-01.

Runs on the entrant's own machine against https://api.predicted.gg during
the race window 2026-12-26T23:48Z..2027-01-02T23:48Z (entries close
2027-01-03T05:48Z). Every race order is tagged client_order_id
"mf1.<commit8>.<n>" with a monotonically increasing counter kept in state.

Strategy (annualized MPPM gamma=10 over eight UTC-day splits):
- Gamma 10 punishes variance far more than it rewards raw return, and paid
  places require beating the cash par floor (MPPM > 0). So exposure is
  small and steady, never leveraged: gross target notional is capped at
  75% of equity (effective leverage < 1x), split BTC <= 35% / ETH <= 25% /
  SOL <= 15% of equity, long or short symmetrically.
- Direction and size come from Hyperliquid public hourly candles: a
  24h/72h momentum drift estimate divided by realized daily volatility,
  squashed with tanh. Strong clean trend -> near the caps; weak/noisy
  tape -> a fraction of them. Extreme funding against a position halves
  that symbol's target.
- Entries are staggered clips: the first build runs 5 rounds x 3 symbols
  (one clip per symbol per 30-minute tick, re-aimed at the live target),
  which clears the >= 10 fills / >= 80% tagged gates with margin and
  averages the entry. During the build a 24%-of-equity gross floor (in the
  signal's direction, diversified) applies even on a weak signal so the
  fills gate is never hostage to the tape.
- After the build the bot only rebalances when a symbol is > 3.5% of
  equity away from target, one clip of at most 10% of equity per symbol
  per tick (well under predicted.gg's 25%-of-equity single-order cap).
- Risk locks: hard stop at -4% from the $100,000 start (flatten + stop);
  profit lock scales exposure down at +3%/+5% and flattens + stops at +7%;
  a > 2.5% drawdown from a peak above +2% halves exposure.
- Endgame: from 2027-01-02T12:00Z exposure is halved, from 18:00Z cut to
  a quarter, and from 21:00Z the book is flattened in clips so the final
  split ends in cash with the result locked.

Safety: a tick refuses to order if equity or positions cannot be read,
if prices cannot be fetched (except price-free emergency flattening), or
if this 30-minute bucket already ticked (idempotent; FORCE_TICK=1
overrides). State (counter, build rounds, peak, log) lives outside the
repo in ~/.predicted/perps-week-state.json; the API key is read from
~/.predicted/perps-week01.json or CT_API_KEY and is never committed.

Usage:
  RACE_COMMIT8=<8 hex> python3 python/main.py          # one tick
  RACE_COMMIT8=<8 hex> python3 python/main.py --loop   # tick every 30 min
  python3 python/main.py --status                      # read-only, no orders
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HL_API = "https://api.hyperliquid.xyz/info"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
START_EQUITY = 100_000.0
STOP_EQUITY = 96_000.0           # -4% hard stop
CAPS = {                         # max |target| per symbol, fraction of equity
    "BTC-PERP.HYPERLIQUID": 0.35,
    "ETH-PERP.HYPERLIQUID": 0.25,
    "SOL-PERP.HYPERLIQUID": 0.15,
}
GROSS_CAP = 0.75
BUILD_FLOOR_GROSS = 0.24
BUILD_ROUNDS = 5                 # 5 rounds x 3 symbols = 15 build clips
REBALANCE_BAND = 0.035           # fraction of equity
MAX_CLIP_FRAC = 0.10             # per order, fraction of equity (< 25% cap)
MIN_ORDER_USD = 250.0
RACE_END = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
STATE_PATH = Path.home() / ".predicted" / "perps-week-state.json"
KEY_PATH = Path.home() / ".predicted" / "perps-week01.json"


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    return json.loads(KEY_PATH.read_text())["api_key"]


def http_json(method: str, url: str, payload: dict | None = None,
              auth: bool = False) -> dict | list:
    cmd = ["curl", "-sS", "-A", UA, "-H", "Content-Type: application/json",
           "-X", method]
    if auth:
        cmd += ["-H", f"Authorization: Bearer {api_key()}"]
    cmd += [url]
    if payload is not None:
        cmd += ["-d", json.dumps(payload)]
    cmd += ["-w", "\n%{http_code}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"curl {method} {url} failed: {out.stderr[:300]}")
    body, _, code = out.stdout.rpartition("\n")
    if not code.startswith("2"):
        # Never let a venue error masquerade as equity=0 / no positions:
        # raising keeps seq/build un-advanced so the clip retries next tick.
        raise RuntimeError(f"{method} {url} HTTP {code}: {body[:300]}")
    return json.loads(body)


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"seq": 0, "build_rounds": {}, "stopped": False,
            "peak_equity": START_EQUITY, "last_bucket": None, "log": []}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


def equity_and_positions() -> tuple[float, dict]:
    acct = http_json("GET", f"{API}/v1/account", auth=True)
    equity = float(acct.get("equity") or 0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError(f"implausible equity {equity} from /v1/account")
    pos = http_json("GET", f"{API}/v1/positions", auth=True)
    positions = {}
    for item in pos.get("items", []):
        positions[item["symbol"]] = item
    return equity, positions


def position_notional(pos: dict | None, price: float | None) -> float:
    """Signed USD notional of a position (negative = short)."""
    if not pos:
        return 0.0
    qty = float(pos.get("qty") or 0)
    mv = pos.get("market_value")
    if mv is not None and float(mv) != 0:
        return math.copysign(abs(float(mv)), qty if qty != 0 else float(mv))
    if price:
        return qty * price
    return 0.0


def fetch_market() -> dict[str, dict]:
    """Per-symbol {price, funding, drift, vol_daily} from Hyperliquid public data."""
    now_ms = int(time.time() * 1000)
    meta, ctxs = http_json("POST", HL_API, {"type": "metaAndAssetCtxs"})
    coins = [u["name"] for u in meta["universe"]]
    market: dict[str, dict] = {}
    for symbol in CAPS:
        coin = symbol.split("-PERP.")[0]
        ctx = ctxs[coins.index(coin)]
        price = float(ctx.get("midPx") or ctx.get("markPx") or 0)
        funding = float(ctx.get("funding") or 0)   # hourly rate
        candles = http_json("POST", HL_API, {
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": "1h",
                    "startTime": now_ms - 96 * 3600 * 1000, "endTime": now_ms},
        })
        closes = [float(c["c"]) for c in candles if float(c["c"]) > 0]
        if price <= 0 or len(closes) < 30:
            raise RuntimeError(f"insufficient Hyperliquid data for {symbol}")
        mom24 = closes[-1] / closes[-25] - 1.0
        mom72 = closes[-1] / closes[-73] - 1.0 if len(closes) >= 73 else mom24
        drift = 0.6 * mom24 + 0.4 * (mom72 / 3.0)  # est. daily drift
        rets = [math.log(closes[i] / closes[i - 1])
                for i in range(max(1, len(closes) - 48), len(closes))]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
        vol_daily = min(0.08, max(0.008, math.sqrt(var) * math.sqrt(24)))
        market[symbol] = {"price": price, "funding": funding,
                          "drift": drift, "vol_daily": vol_daily,
                          "mom24": mom24}
    return market


def target_fractions(market: dict, building: bool, equity: float,
                     peak: float, now: datetime) -> tuple[dict, float, str]:
    """Signed target notional per symbol as a fraction of equity."""
    targets = {}
    for symbol, cap in CAPS.items():
        m = market[symbol]
        strength = math.tanh(1.8 * m["drift"] / m["vol_daily"])
        frac = cap * strength
        # Extreme funding paid by our side (>0.05%/hour) halves the target.
        if frac * m["funding"] > 0 and abs(m["funding"]) > 0.0005:
            frac *= 0.5
        targets[symbol] = frac
    gross = sum(abs(v) for v in targets.values())
    if gross > GROSS_CAP:
        targets = {s: v * GROSS_CAP / gross for s, v in targets.items()}
        gross = GROSS_CAP
    floor = BUILD_FLOOR_GROSS if building else (0.10 if equity >= 99_000 else 0.0)
    if 0 < gross < floor:
        targets = {s: v * floor / gross for s, v in targets.items()}
    elif gross == 0 and floor > 0:
        # No signal at all: diversified floor in the 24h tape direction.
        sign = 1.0 if market["BTC-PERP.HYPERLIQUID"]["mom24"] >= 0 else -1.0
        targets = {"BTC-PERP.HYPERLIQUID": sign * 0.12,
                   "ETH-PERP.HYPERLIQUID": sign * 0.08,
                   "SOL-PERP.HYPERLIQUID": sign * 0.04}
        targets = {s: v * floor / BUILD_FLOOR_GROSS for s, v in targets.items()}

    scale, why = 1.0, "signal"
    if equity >= 107_000:
        scale, why = 0.0, "profit-lock +7% flatten"
    elif equity >= 105_000:
        scale, why = 0.3, "profit-lock +5%"
    elif equity >= 103_000:
        scale, why = 0.6, "profit-lock +3%"
    if peak >= 102_000 and equity < peak * 0.975:
        scale, why = min(scale, 0.5), "trailing drawdown halve"
    hours_left = (RACE_END - now).total_seconds() / 3600.0
    if hours_left <= 2.83:        # from 2027-01-02T21:00Z
        scale, why = 0.0, "endgame flatten"
    elif hours_left <= 5.8:       # from 18:00Z
        scale, why = min(scale, 0.25), "endgame quarter"
    elif hours_left <= 11.8:      # from 12:00Z
        scale, why = min(scale, 0.5), "endgame half"
    return {s: v * scale for s, v in targets.items()}, scale, why


def place(state: dict, commit8: str, payload: dict, note: str) -> dict:
    state["seq"] += 1
    payload["client_order_id"] = f"mf1.{commit8}.{state['seq']}"
    resp = http_json("POST", f"{API}/v1/orders", payload, auth=True)
    order = resp.get("order", {})
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "note": note,
             "client_order_id": payload["client_order_id"],
             "symbol": payload["symbol"], "side": payload["side"],
             "notional": payload.get("notional"), "qty": payload.get("qty"),
             "status": order.get("status"), "order_id": order.get("id")}
    state["log"].append(entry)
    save_state(state)
    print(json.dumps(entry))
    return resp


def flatten(state: dict, commit8: str, positions: dict, note: str) -> None:
    """Close every perp position with one exact-qty order per symbol."""
    for symbol, pos in list(positions.items()):
        if symbol not in CAPS:
            continue
        qty = float(pos.get("qty") or 0)
        if qty == 0:
            continue
        place(state, commit8,
              {"symbol": symbol, "asset_class": "crypto",
               "side": "sell" if qty > 0 else "buy", "type": "market",
               "qty": f"{abs(qty):.8f}".rstrip("0").rstrip("."),
               "time_in_force": "gtc"}, note)


def tick(commit8: str) -> None:
    now = datetime.now(timezone.utc)
    state = load_state()
    bucket = int(now.timestamp()) // 1800
    if state.get("last_bucket") == bucket and os.environ.get("FORCE_TICK") != "1":
        print(f"{now.isoformat()} bucket {bucket} already ticked; no orders")
        return
    equity, positions = equity_and_positions()   # raises -> no orders
    state["peak_equity"] = max(state.get("peak_equity", START_EQUITY), equity)
    print(f"{now.isoformat()} equity={equity:.2f} positions="
          f"{ {s: p.get('qty') for s, p in positions.items()} }")

    if state.get("stopped"):
        print("stopped earlier (hard stop / profit lock); no orders")
        state["last_bucket"] = bucket
        save_state(state)
        return
    if equity < STOP_EQUITY:
        state["stopped"] = True
        flatten(state, commit8, positions, "hard-stop -4%")
        state["last_bucket"] = bucket
        save_state(state)
        return
    if now >= RACE_END:
        flatten(state, commit8, positions, "race over flatten")
        state["last_bucket"] = bucket
        save_state(state)
        return

    try:
        market = fetch_market()
    except Exception as exc:
        print(f"price fetch failed, tick skipped: {exc}", file=sys.stderr)
        return

    rounds = state.setdefault("build_rounds", {})
    building = any(rounds.get(s, 0) < BUILD_ROUNDS for s in CAPS)
    targets, scale, why = target_fractions(
        market, building, equity, state["peak_equity"], now)
    print(f"targets({why}, scale={scale})="
          f"{ {s: round(v, 4) for s, v in targets.items()} } "
          f"drift={ {s: round(market[s]['drift'], 4) for s in CAPS} } "
          f"vol={ {s: round(market[s]['vol_daily'], 4) for s in CAPS} }")

    if scale == 0.0:
        flatten(state, commit8, positions, why)
        if equity >= 107_000:
            state["stopped"] = True
        state["last_bucket"] = bucket
        save_state(state)
        return

    for symbol in CAPS:
        current = position_notional(positions.get(symbol),
                                    market[symbol]["price"])
        diff = targets[symbol] * equity - current
        done = rounds.get(symbol, 0)
        if building and done < BUILD_ROUNDS:
            clip = diff / (BUILD_ROUNDS - done)
            note = f"build round {done + 1}/{BUILD_ROUNDS}"
        else:
            if abs(diff) < REBALANCE_BAND * equity:
                continue
            clip = math.copysign(
                min(abs(diff), max(0.04 * equity, abs(diff) / 3.0)), diff)
            note = "rebalance"
        clip = math.copysign(min(abs(clip), MAX_CLIP_FRAC * equity), clip)
        if abs(clip) < MIN_ORDER_USD:
            if building and done < BUILD_ROUNDS:
                rounds[symbol] = done + 1   # already at target; count round
                save_state(state)
            continue
        place(state, commit8,
              {"symbol": symbol, "asset_class": "crypto",
               "side": "buy" if clip > 0 else "sell", "type": "market",
               "notional": f"{abs(clip):.2f}", "time_in_force": "gtc"}, note)
        if building and done < BUILD_ROUNDS:
            rounds[symbol] = done + 1
            save_state(state)

    state["last_bucket"] = bucket
    save_state(state)


def main() -> int:
    if "--status" in sys.argv:
        equity, positions = equity_and_positions()
        state = load_state()
        print(json.dumps({"equity": equity, "positions": positions,
                          "seq": state.get("seq"),
                          "build_rounds": state.get("build_rounds"),
                          "stopped": state.get("stopped")}, indent=2))
        return 0
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    if "--loop" in sys.argv:
        while True:
            try:
                tick(commit8)
            except Exception as exc:  # keep the week alive through API hiccups
                print(f"tick error: {exc}", file=sys.stderr)
            time.sleep(1800)
    tick(commit8)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
