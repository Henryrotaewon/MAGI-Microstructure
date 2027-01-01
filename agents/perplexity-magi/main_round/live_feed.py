"""Live public market-data and FX candle adapters for Perplexity MAGI main round.

Uses Python standard library only (no external packages, no API keys, no real orders).
Endpoints:
- Upbit KRW spot orderbook: https://api.upbit.com/v1/orderbook
- Upbit KRW-USDT 1m candles (primary FX): https://api.upbit.com/v1/candles/minutes/1
- Bithumb USDT_KRW 1m candles (failover FX ONLY with outage evidence):
  https://api.bithumb.com/public/candlestick/USDT_KRW/1m
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import time
from typing import Any, Callable
import urllib.parse
import urllib.request

from .ledger import FxCandleRecord, QuoteRecord
from .rules import FX_FAILOVER_SOURCE, FX_PRIMARY_SOURCE, floor_minute_ts

UPBIT_ORDERBOOK_URL = "https://api.upbit.com/v1/orderbook"
UPBIT_WEB_EXCHANGE_URL = "https://upbit.com/exchange"
UPBIT_WEB_CRIX_ORDERBOOK_URL = "https://crix-api-endpoint.upbit.com/v1/crix/orderbook"
RULE_2_7_WEB_FALLBACK_NOTE = "웹 화면 시세·발행 시각 없음"
DIGITALX_ORDERBOOK_URL = "https://api.korbit.co.kr/v2/orderbook"
UPBIT_CANDLES_1M_URL = "https://api.upbit.com/v1/candles/minutes/1"
BITHUMB_CANDLES_1M_URL = "https://api.bithumb.com/public/candlestick/USDT_KRW/1m"
DEFAULT_TIMEOUT_SECONDS = 5.0
USER_AGENT = "perplexity-magi-main-round/1.0"

HttpGetJson = Callable[[str, float], Any]


def default_http_get_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Fetch JSON over HTTPS using stdlib urllib."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def _sha256_prefix(obj: Any, length: int = 12) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:length]


def _now_decimal() -> Decimal:
    return Decimal(f"{time.time():.6f}")


def _parse_upbit_utc_ts(iso_utc: str) -> Decimal:
    # Upbit returns e.g. "2026-12-30T06:07:00" (naive UTC)
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return Decimal(str(int(dt.timestamp())))


def _format_upbit_to_utc(epoch_seconds: Decimal) -> str:
    dt = datetime.fromtimestamp(int(epoch_seconds), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_upbit_orderbook(
    payload: list[dict[str, Any]],
    *,
    side: str,
    received_ts: Decimal,
) -> list[QuoteRecord]:
    """Parse Upbit orderbook response into QuoteRecord items for top-of-book."""
    if side not in ("buy", "sell"):
        raise ValueError(f"invalid side: {side}")
    records: list[QuoteRecord] = []
    for item in payload:
        units = item.get("orderbook_units") or []
        if not units:
            continue
        top = units[0]
        market = str(item["market"])
        ex_ts = Decimal(str(item["timestamp"])) / Decimal("1000")
        price_key = "ask_price" if side == "buy" else "bid_price"
        size_key = "ask_size" if side == "buy" else "bid_size"
        price = Decimal(str(top[price_key]))
        qty = Decimal(str(top[size_key]))
        if price <= Decimal("0") or qty <= Decimal("0"):
            # Never emit a fake 0-KRW quote when the orderbook contains invalid values.
            continue
        parsed_levels = tuple(
            (Decimal(str(u[price_key])), Decimal(str(u[size_key])))
            for u in units
            if Decimal(str(u[price_key])) > 0 and Decimal(str(u[size_key])) > 0
        )
        if not parsed_levels:
            continue
        ver_digest = _sha256_prefix({
            "market": market,
            "timestamp": item["timestamp"],
            "ask_price": top["ask_price"],
            "bid_price": top["bid_price"],
            "ask_size": top["ask_size"],
            "bid_size": top["bid_size"],
        }, length=12)
        records.append(QuoteRecord(
            exchange="upbit_krw",
            symbol=market,
            book_version=f"{item['timestamp']}-{ver_digest}",
            side=side,
            price=price,
            available_qty=qty,
            exchange_ts=ex_ts,
            received_ts=received_ts,
            levels=parsed_levels,
        ))
    return records


def fetch_upbit_orderbook(
    markets: list[str],
    *,
    side: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> list[QuoteRecord]:
    """Fetch live Upbit KRW spot orderbook snapshots."""
    if not markets:
        return []
    qs = urllib.parse.urlencode({"markets": ",".join(markets)})
    url = f"{UPBIT_ORDERBOOK_URL}?{qs}"
    payload = http_get(url, timeout)
    received_ts = _now_decimal()
    if not isinstance(payload, list):
        raise ValueError(f"unexpected Upbit orderbook payload type: {type(payload).__name__}")
    return parse_upbit_orderbook(payload, side=side, received_ts=received_ts)


def parse_upbit_web_crix_orderbook(
    payload: list[dict[str, Any]],
    *,
    side: str,
    received_ts: Decimal,
) -> tuple[list[QuoteRecord], bool]:
    """Parse Upbit official web CRIX orderbook JSON into QuoteRecord items.

    Returns `(records, used_received_ts_fallback)` where the boolean is True if any
    record lacked an exchange timestamp and used `received_ts` per Rule 2-7.
    """
    if side not in ("buy", "sell"):
        raise ValueError(f"invalid side: {side}")
    records: list[QuoteRecord] = []
    used_received_ts_fallback = False
    for item in payload:
        units = item.get("orderbookUnits") or item.get("orderbook_units") or []
        if not units:
            continue
        raw_code = str(item.get("code") or item.get("market") or "")
        market = raw_code.replace("CRIX.UPBIT.", "")
        if not market:
            continue
        raw_ts = item.get("timestamp")
        if raw_ts is None:
            ex_ts = received_ts
            used_received_ts_fallback = True
            ts_tag = f"web-{int(received_ts * 1000)}"
        else:
            ex_ts = Decimal(str(raw_ts)) / Decimal("1000")
            ts_tag = str(raw_ts)
        price_key_camel = "askPrice" if side == "buy" else "bidPrice"
        size_key_camel = "askSize" if side == "buy" else "bidSize"
        price_key_snake = "ask_price" if side == "buy" else "bid_price"
        size_key_snake = "ask_size" if side == "buy" else "bid_size"

        def _extract_level(unit: dict[str, Any]) -> tuple[Decimal, Decimal]:
            p_raw = unit.get(price_key_camel, unit.get(price_key_snake))
            q_raw = unit.get(size_key_camel, unit.get(size_key_snake))
            if p_raw is None or q_raw is None:
                return Decimal("0"), Decimal("0")
            return Decimal(str(p_raw)), Decimal(str(q_raw))

        top_price, top_qty = _extract_level(units[0])
        if top_price <= Decimal("0") or top_qty <= Decimal("0"):
            continue
        parsed_levels = tuple(
            (p, q)
            for p, q in (_extract_level(u) for u in units)
            if p > Decimal("0") and q > Decimal("0")
        )
        if not parsed_levels:
            continue
        ver_digest = _sha256_prefix({
            "source": "upbit_web_crix",
            "market": market,
            "timestamp": ts_tag,
            "price": str(top_price),
            "qty": str(top_qty),
        }, length=12)
        records.append(QuoteRecord(
            exchange="upbit_krw",
            symbol=market,
            book_version=f"web-{ts_tag}-{ver_digest}",
            side=side,
            price=top_price,
            available_qty=top_qty,
            exchange_ts=ex_ts,
            received_ts=received_ts,
            levels=parsed_levels,
        ))
    return records, used_received_ts_fallback


def fetch_upbit_web_orderbook_fallback(
    markets: list[str],
    *,
    side: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> tuple[list[QuoteRecord], str | None]:
    """Rule 2-7 fallback: fetch Upbit official web CRIX orderbook when REST API fails.

    Returns `(records, rule_2_7_note)`.
    Never fabricates a 0-KRW price or substitutes last-trade price.
    """
    if not markets:
        return [], None
    codes = ",".join(f"CRIX.UPBIT.{m}" for m in markets)
    qs = urllib.parse.urlencode({"codes": codes})
    url = f"{UPBIT_WEB_CRIX_ORDERBOOK_URL}?{qs}"
    payload = http_get(url, timeout)
    received_ts = _now_decimal()
    if not isinstance(payload, list):
        raise ValueError(f"unexpected Upbit web orderbook payload type: {type(payload).__name__}")
    records, missing_ex_ts = parse_upbit_web_crix_orderbook(
        payload,
        side=side,
        received_ts=received_ts,
    )
    note = RULE_2_7_WEB_FALLBACK_NOTE if missing_ex_ts else "웹 화면 시세 대체 경로(발행 시각 확인)"
    return records, note


def parse_digitalx_orderbook(
    payload: dict[str, Any],
    *,
    symbol: str,
    side: str,
    received_ts: Decimal,
) -> QuoteRecord:
    """Parse DigitalX (formerly Korbit) v2 orderbook response into a top-of-book QuoteRecord."""
    if side not in ("buy", "sell"):
        raise ValueError(f"invalid side: {side}")
    if not payload.get("success"):
        raise ValueError(f"DigitalX orderbook response unsuccessful: {payload!r}")
    data = payload.get("data") or {}
    levels = data.get("asks" if side == "buy" else "bids") or []
    if not levels:
        raise ValueError(f"DigitalX orderbook has no {side} levels for {symbol}")
    top = levels[0]
    raw_ts = data["timestamp"]
    ex_ts = Decimal(str(raw_ts)) / Decimal("1000")
    price = Decimal(str(top["price"]))
    qty = Decimal(str(top["qty"]))
    ver_digest = _sha256_prefix({
        "symbol": symbol,
        "timestamp": raw_ts,
        "asks_0": (data.get("asks") or [None])[0],
        "bids_0": (data.get("bids") or [None])[0],
    }, length=12)
    return QuoteRecord(
        exchange="digitalx_krw",
        symbol=symbol.lower(),
        book_version=f"{raw_ts}-{ver_digest}",
        side=side,
        price=price,
        available_qty=qty,
        exchange_ts=ex_ts,
        received_ts=received_ts,
    )


def fetch_digitalx_orderbook(
    symbol: str = "btc_krw",
    *,
    side: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> QuoteRecord:
    """Fetch live DigitalX (formerly Korbit) KRW spot orderbook snapshot."""
    qs = urllib.parse.urlencode({"symbol": symbol.lower()})
    url = f"{DIGITALX_ORDERBOOK_URL}?{qs}"
    payload = http_get(url, timeout)
    received_ts = _now_decimal()
    if not isinstance(payload, dict):
        raise ValueError(f"unexpected DigitalX orderbook payload type: {type(payload).__name__}")
    return parse_digitalx_orderbook(payload, symbol=symbol, side=side, received_ts=received_ts)


def parse_upbit_fx_candles(
    payload: list[dict[str, Any]],
    *,
    received_ts: Decimal,
) -> list[FxCandleRecord]:
    """Parse Upbit KRW-USDT 1m candle JSON into FxCandleRecord items."""
    records: list[FxCandleRecord] = []
    for row in payload:
        start_ts = _parse_upbit_utc_ts(str(row["candle_date_time_utc"]))
        end_ts = start_ts + Decimal("60")
        close = Decimal(str(row["trade_price"]))
        digest = _sha256_prefix(row, length=12)
        records.append(FxCandleRecord(
            source=FX_PRIMARY_SOURCE,
            candle_start_ts=start_ts,
            candle_end_ts=end_ts,
            close_krw_per_usdt=close,
            received_ts=received_ts,
            raw_ref=f"upbit:KRW-USDT:1m:{int(start_ts)}:sha256:{digest}",
            outage_evidence=None,
        ))
    return records


def fetch_upbit_fx_candles(
    *,
    ref_ts: Decimal | None = None,
    count: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    include_prior_lookup: bool = True,
    http_get: HttpGetJson = default_http_get_json,
) -> list[FxCandleRecord]:
    """Fetch Upbit KRW-USDT 1m candles.

    When ref_ts is provided and the exact primary candle (ending at floor_minute_ts(ref_ts))
    is absent from the recent batch (e.g., quiet minute with no trades), performs a
    targeted historical lookup `to=<primary_start_utc>&count=1` to obtain the most
    recent completed prior candle per the 2026-12-30 12:51 organizer ruling.
    """
    qs = urllib.parse.urlencode({"market": "KRW-USDT", "count": str(count)})
    url = f"{UPBIT_CANDLES_1M_URL}?{qs}"
    payload = http_get(url, timeout)
    received_ts = _now_decimal()
    if not isinstance(payload, list):
        raise ValueError(f"unexpected Upbit candle payload type: {type(payload).__name__}")
    candles = parse_upbit_fx_candles(payload, received_ts=received_ts)

    if ref_ts is not None and include_prior_lookup:
        expected_end = floor_minute_ts(ref_ts)
        expected_start = expected_end - Decimal("60")
        has_primary = any(c.candle_end_ts == expected_end for c in candles)
        has_prior = any(c.candle_end_ts <= expected_start for c in candles)
        seen_starts = {c.candle_start_ts for c in candles}

        # If ref_ts is strictly older than the newest batch window, fetch candles ending up to expected_end
        if not has_primary and (not candles or min(c.candle_start_ts for c in candles) > expected_end):
            hist_qs = urllib.parse.urlencode({
                "market": "KRW-USDT",
                "count": "10",
                "to": _format_upbit_to_utc(expected_end),
            })
            hist_payload = http_get(f"{UPBIT_CANDLES_1M_URL}?{hist_qs}", timeout)
            hist_received_ts = _now_decimal()
            if isinstance(hist_payload, list):
                for c in parse_upbit_fx_candles(hist_payload, received_ts=hist_received_ts):
                    if c.candle_start_ts not in seen_starts:
                        candles.append(c)
                        seen_starts.add(c.candle_start_ts)
                has_primary = any(c.candle_end_ts == expected_end for c in candles)
                has_prior = any(c.candle_end_ts <= expected_start for c in candles)

        if not has_primary and not has_prior:
            to_iso = _format_upbit_to_utc(expected_start)
            prior_qs = urllib.parse.urlencode({"market": "KRW-USDT", "count": "1", "to": to_iso})
            prior_url = f"{UPBIT_CANDLES_1M_URL}?{prior_qs}"
            prior_payload = http_get(prior_url, timeout)
            prior_received_ts = _now_decimal()
            if isinstance(prior_payload, list):
                for c in parse_upbit_fx_candles(prior_payload, received_ts=prior_received_ts):
                    if c.candle_start_ts not in seen_starts:
                        candles.append(c)
                        seen_starts.add(c.candle_start_ts)
    return candles


def fetch_upbit_hourly_candles(
    market: str,
    *,
    count: int = 36,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> list[dict[str, Any]]:
    """Fetch Upbit 60-minute candles (newest-first) for strategy signals."""
    qs = urllib.parse.urlencode({"market": market, "count": str(count)})
    url = f"https://api.upbit.com/v1/candles/minutes/60?{qs}"
    payload = http_get(url, timeout)
    if not isinstance(payload, list):
        raise ValueError(f"unexpected Upbit 60m candle payload type: {type(payload).__name__}")
    return payload


def parse_bithumb_fx_candles(
    payload: dict[str, Any],
    *,
    received_ts: Decimal,
    outage_evidence: str,
    limit: int = 10,
) -> list[FxCandleRecord]:
    """Parse Bithumb USDT_KRW 1m candle JSON (failover only; requires outage_evidence)."""
    if not outage_evidence:
        raise ValueError("bithumb failover requires non-empty outage_evidence")
    rows = payload.get("data") or []
    if not isinstance(rows, list):
        return []
    records: list[FxCandleRecord] = []
    for row in rows[-limit:]:
        # [ts_ms, open, close, high, low, volume]
        start_ts = Decimal(str(int(row[0]) // 1000))
        end_ts = start_ts + Decimal("60")
        close = Decimal(str(row[2]))
        digest = _sha256_prefix(row, length=12)
        records.append(FxCandleRecord(
            source=FX_FAILOVER_SOURCE,
            candle_start_ts=start_ts,
            candle_end_ts=end_ts,
            close_krw_per_usdt=close,
            received_ts=received_ts,
            raw_ref=f"bithumb:USDT_KRW:1m:{int(start_ts)}:sha256:{digest}",
            outage_evidence=outage_evidence,
        ))
    return records


def fetch_fx_candidates_with_failover(
    *,
    ref_ts: Decimal,
    count: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> tuple[list[FxCandleRecord], str | None]:
    """Fetch primary Upbit FX candles; fail over to Bithumb only on Upbit error."""
    try:
        candles = fetch_upbit_fx_candles(
            ref_ts=ref_ts,
            count=count,
            timeout=timeout,
            include_prior_lookup=True,
            http_get=http_get,
        )
        return candles, None
    except Exception as exc:
        evidence = f"upbit_fx_error:{type(exc).__name__}:{str(exc)[:180]}@ts={_now_decimal()}"
        payload = http_get(BITHUMB_CANDLES_1M_URL, timeout)
        received_ts = _now_decimal()
        candles = parse_bithumb_fx_candles(
            payload,
            received_ts=received_ts,
            outage_evidence=evidence,
            limit=count,
        )
        return candles, evidence


def verify_ledger_hash_chain(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Recompute seq, prev_hash, and SHA-256 hash links across all ledger events."""
    prev_hash = "GENESIS"
    for idx, ev in enumerate(events, start=1):
        if ev.get("seq") != idx:
            return {"ok": False, "error": f"seq mismatch at {idx}: got {ev.get('seq')}"}
        if ev.get("prev_hash") != prev_hash:
            return {"ok": False, "error": f"prev_hash mismatch at seq {idx}"}
        body = {k: v for k, v in ev.items() if k != "hash"}
        expected = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        if ev.get("hash") != expected:
            return {"ok": False, "error": f"hash mismatch at seq {idx}"}
        prev_hash = expected
    return {
        "ok": True,
        "count": len(events),
        "head_hash": prev_hash,
    }
