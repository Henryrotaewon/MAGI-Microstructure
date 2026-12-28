"""AURORA Dot candidate: public Upbit evidence parser, never an order route.
Reference: https://docs.upbit.com/kr/reference/list-orderbooks
https://docs.upbit.com/kr/reference/list-candles-minutes
Raw payloads are caller-supplied. No background fetching or official scoring.
"""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from preflight import Quote, Blocked, age, dec, require
from readiness_v2 import MinuteFX, aware

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

def payload(raw):
    require(isinstance(raw, bytes), "raw response bytes required")
    try:
        value = json.loads(raw, parse_float=Decimal,
                           parse_constant=lambda s: (_ for _ in ()).throw(ValueError(s)))
    except (TypeError, ValueError) as exc:
        raise Blocked("invalid response JSON") from exc
    require(isinstance(value, list) and bool(value) and all(isinstance(x,dict) for x in value),
            "empty or invalid response")
    return value

def millis(value):
    require(type(value) is int and value >= 0, "exchange milliseconds required")
    return EPOCH + timedelta(milliseconds=value)

def utc_candle(value):
    t = datetime.fromisoformat(value)
    require(t.tzinfo is None or t.utcoffset() == timedelta(0), "candle timestamp not UTC")
    return t.replace(tzinfo=UTC)

def evidence(raw):
    return "sha256:" + sha256(raw).hexdigest()

def upbit_quote(raw, market, requested_at, received_at, signal_at, now):
    """Only ungrouped KRW book, exchange timestamp freshness, no cached pre-signal request."""
    require(isinstance(market, str) and market.startswith("KRW-"), "KRW market required")
    require(aware(signal_at) < aware(requested_at) <= aware(received_at) <= aware(now),
            "request must follow signal")
    age(now, requested_at)
    rows = [x for x in payload(raw) if x.get("market") == market]
    require(len(rows) == 1, "missing or duplicate requested market")
    row = rows[0]
    try:
        require(dec(row.get("level", 0)) == 0, "grouped orderbook prohibited")
        t = millis(row["timestamp"])
        units = row["orderbook_units"]
        require(isinstance(units,list), "invalid orderbook units")
        bids = tuple((dec(x["bid_price"],positive=True), dec(x["bid_size"],positive=True)) for x in units)
        asks = tuple((dec(x["ask_price"],positive=True), dec(x["ask_size"],positive=True)) for x in units)
        quote = Quote("upbit", market.removeprefix("KRW-")+"/KRW", "spot",
                      f"upbit:{market}:{row['timestamp']}", t, received_at, bids, asks)
        quote.validate(now, signal_at)
    except (KeyError, TypeError, OverflowError) as exc:
        raise Blocked("incomplete orderbook evidence") from exc
    return quote, evidence(raw)

def upbit_minute_fx(raw, requested_at, received_at, now):
    """Only exact preceding completed KRW-USDT minute; no interpolation or fallback."""
    boundary = aware(now).replace(second=0, microsecond=0)
    require(boundary <= aware(requested_at) <= aware(received_at) <= aware(now),
            "FX requested before candle close or received after valuation")
    want = boundary - timedelta(minutes=1)
    matches = []
    try:
        for row in payload(raw):
            if row.get("market") != "KRW-USDT":
                continue
            start = utc_candle(row["candle_date_time_utc"])
            if start != want:
                continue
            require(start <= millis(row["timestamp"]) < boundary, "candle last trade outside minute")
            matches.append((start,dec(row["trade_price"],positive=True)))
        require(len(matches)==1, "missing or duplicate preceding completed FX minute")
    except (KeyError, TypeError, OverflowError, ValueError) as exc:
        if isinstance(exc, Blocked): raise
        raise Blocked("invalid candle evidence") from exc
    fx = MinuteFX("upbit", matches[0][1], matches[0][0], received_at, evidence(raw))
    fx.validate(now)
    return fx
