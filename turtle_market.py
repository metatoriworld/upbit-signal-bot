"""Read-only Upbit data and completed-day Turtle indicators."""
import datetime as dt
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

UTC = dt.timezone.utc
KST = dt.timezone(dt.timedelta(hours=9))


class APIError(RuntimeError):
    def __init__(self, service, status=None):
        self.status = status
        super().__init__(f"{service} HTTP {status}" if status else f"{service} network/response error")


def request(url, payload=None, *, method=None, headers=None, service="API"):
    """Never include credential-bearing URLs or response bodies in errors."""
    req = urllib.request.Request(
        url, data=None if payload is None else json.dumps(payload).encode(),
        method=method, headers={"Accept": "application/json", "Content-Type": "application/json",
                                "User-Agent": "TurtleAlerts/2.0", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise APIError(service, error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise APIError(service) from None


def trading_day(now=None):
    return (now or dt.datetime.now(UTC)).astimezone(UTC).date().isoformat()


def clock(now=None):
    return (now or dt.datetime.now(UTC)).astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def fmt(value):
    return "조회 불가" if value is None else f"{value:,.8f}".rstrip("0").rstrip(".")


def positive(value):
    result = float(str(value).replace(",", ""))
    if not math.isfinite(result) or result <= 0:
        raise ValueError("Expected a positive finite number")
    return result


def calculate_levels(candles, day):
    """55/20 calendar days excluding live candle; Wilder ATR(20).

    Missing non-trading days carry the previous close (zero range). We never
    invent pre-listing history. ATR uses up to 200 completed calendar days.
    """
    end = dt.date.fromisoformat(day)
    by_day = {}
    for row in candles:
        date = dt.date.fromisoformat(row["candle_date_time_utc"][:10])
        if date >= end:
            continue
        high, low, close = (positive(row[k]) for k in ("high_price", "low_price", "trade_price"))
        if not low <= close <= high:
            raise ValueError("Invalid daily OHLC")
        by_day[date] = (high, low, close)
    if not by_day or (end - min(by_day)).days < 55:
        return None
    start = max(min(by_day), end - dt.timedelta(days=200))
    earlier = [d for d in by_day if d < start]
    previous = by_day[max(earlier)][2] if earlier else None
    rows, ranges = [], []
    date = start
    while date < end:
        if date in by_day:
            high, low, close = by_day[date]
        elif previous is not None:
            high = low = close = previous
        else:
            raise ValueError("No price available before missing day")
        tr = high - low if previous is None else max(high - low, abs(high - previous), abs(low - previous))
        rows.append((high, low, close))
        ranges.append(tr)
        previous = close
        date += dt.timedelta(days=1)
    atr = sum(ranges[:20]) / 20
    for tr in ranges[20:]:
        atr = (19 * atr + tr) / 20
    return {"high": max(r[0] for r in rows[-55:]), "low20": min(r[1] for r in rows[-20:]),
            "n": atr, "day": day}


class Upbit:
    def __init__(self):
        self.last_request = 0.0

    def get(self, path, params=None):
        url = "https://api.upbit.com/v1" + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(3):
            time.sleep(max(0, .15 - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            try:
                return request(url, service="Upbit")
            except APIError as error:
                if attempt == 2 or error.status not in (None, 429, 500, 502, 503, 504):
                    raise
                time.sleep(2 ** (attempt + 1))

    def markets(self):
        return {r["market"]: r["korean_name"] for r in self.get("/market/all", {"is_details": "false"})
                if r["market"].startswith("KRW-")}

    def levels(self, market, day):
        candles = self.get("/candles/days", {"market": market, "count": 200, "to": day + "T00:00:00Z"})
        return calculate_levels(candles, day)

    def prices(self, codes):
        result = {}
        codes = sorted(set(codes))
        for start in range(0, len(codes), 70):
            try:
                for row in self.get("/ticker", {"markets": ",".join(codes[start:start + 70])}):
                    result[row["market"]] = positive(row["trade_price"])
            except (APIError, ValueError):
                print("Upbit price batch unavailable; no signals for missing prices.")
        return result
