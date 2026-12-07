
import os
import re
import time
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed

# ==========================================
# صياد السيولة - NASDAQ
# تحليل شموع 3 دقائق
# ==========================================

NY = ZoneInfo("America/New_York")

MIN_PRICE = 0.01
MAX_PRICE = 30.00

VOLUME_MULTIPLIER = 1.8
MIN_MOMENTUM = 0.15
MIN_DOLLAR_VOLUME = 10000

MAX_WORKERS = 10
REQUEST_TIMEOUT = 15

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*"
}

session = requests.Session()
session.headers.update(HEADERS)


# ==========================================
# 1 - جلب جميع أسهم ناسداك
# ==========================================


def get_nasdaq_symbols():

    url = "https://api.nasdaq.com/api/screener/stocks"

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/",
        "Accept-Language": "en-US,en;q=0.9"
    }

    symbols = set()
    offset = 0
    limit = 500

    while True:

        params = {
            "tableonly": "false",
            "limit": limit,
            "offset": offset,
            "exchange": "nasdaq",
            "download": "true"
        }

        try:

            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=30
            )

            response.raise_for_status()

            payload = response.json()

            data = payload.get("data") or {}
            rows = data.get("rows") or []

            if not rows:
                print("ناسداك لم يرجع بيانات.")
                print("استجابة الخادم:", str(payload)[:1000])
                break

            print(
                f"تم استلام {len(rows)} سهم، "
                f"الإزاحة: {offset}"
            )

            for stock in rows:

                symbol = str(
                    stock.get("symbol", "")
                ).strip().upper()

                price_text = str(
                    stock.get("lastsale", "")
                )

                price_text = re.sub(
                    r"[^0-9.]",
                    "",
                    price_text
                )

                try:
                    price = float(price_text)
                except ValueError:
                    continue

                if (
                    symbol
                    and MIN_PRICE <= price <= MAX_PRICE
                    and not re.search(r"[^A-Z0-9-]", symbol)
                ):
                    symbols.add(symbol)

            if len(rows) < limit:
                break

            offset += limit

        except Exception as error:

            print("خطأ جلب قائمة ناسداك:", error)
            break

    print("إجمالي الأسهم المؤهلة:", len(symbols))

    return sorted(symbols)


    url = "https://api.nasdaq.com/api/screener/stocks"

    symbols = set()
    offset = 0
    limit = 5000

    while True:

        params = {
            "tableonly": "true",
            "limit": limit,
            "offset": offset,
            "exchange": "nasdaq"
        }

        try:
            response = session.get(
                url,
                params=params,
                timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()

            data = response.json().get("data") or {}
            rows = data.get("rows") or []

            if not rows:
                break

            for stock in rows:

                symbol = stock.get("symbol", "").strip()
                price_text = stock.get("lastsale", "")

                price_text = re.sub(
                    r"[^0-9.]",
                    "",
                    str(price_text)
                )

                try:
                    price = float(price_text)
                except ValueError:
                    continue

                if (
                    symbol
                    and MIN_PRICE <= price <= MAX_PRICE
                ):
                    symbols.add(symbol)

            if len(rows) < limit:
                break

            offset += limit

        except Exception as error:
            print("خطأ جلب قائمة ناسداك:", error)
            break

    return sorted(symbols)


# ==========================================
# 2 - جلب بيانات الدقيقة من Yahoo Finance
# ==========================================

def get_stock_data(symbol):

    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + symbol
    )

    params = {
        "range": "1d",
        "interval": "1m",
        "includePrePost": "false"
    }

    try:

        response = requests.get(
            url,
            params=params,
            headers=HEADERS,
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()

        result = response.json()["chart"]["result"]

        if not result:
            return None

        data = result[0]

        timestamps = data.get("timestamp", [])
        quote = data["indicators"]["quote"][0]

        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        bars = []

        for i, timestamp in enumerate(timestamps):

            values = [
                opens[i],
                highs[i],
                lows[i],
                closes[i],
                volumes[i]
            ]

            if any(value is None for value in values):
                continue

            dt = datetime.fromtimestamp(
                timestamp, NY
            )

            bars.append({
                "time": dt,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": int(volumes[i] or 0)
            })

        return bars

    except Exception as error:
        print(f"خطأ بيانات {symbol}: {error}")
        return None


# ==========================================
# 3 - تكوين شموع 3 دقائق
# ==========================================

def build_three_minute_candles(bars):

    grouped = {}

    now = datetime.now(NY)

    for bar in bars:

        dt = bar["time"]

        minute_group = (dt.minute // 3) * 3

        candle_time = dt.replace(
            minute=minute_group,
            second=0,
            microsecond=0
        )

        # تجاهل الشمعة التي لم تكتمل
        if candle_time + timedelta(minutes=3) > now:
            continue

        key = candle_time

        if key not in grouped:

            grouped[key] = {
                "time": candle_time,
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "volume": bar["volume"]
            }

        else:

            candle = grouped[key]

            candle["high"] = max(
                candle["high"], bar["high"]
            )

            candle["low"] = min(
                candle["low"], bar["low"]
            )

            candle["close"] = bar["close"]

            candle["volume"] += bar["volume"]

    return sorted(
        grouped.values(),
        key=lambda x: x["time"]
    )


# ==========================================
# 4 - تحليل السيولة والفوليوم والزخم
# ==========================================

def analyze_stock(symbol, candles):

    if len(candles) < 22:
        return None

    current = candles[-1]
    previous = candles[-2]

    history = candles[-22:-2]

    price = current["close"]

    if not MIN_PRICE <= price <= MAX_PRICE:
        return None

    average_volume = sum(
        c["volume"] for c in history
    ) / len(history)

    if average_volume <= 0:
        return None

    volume_ratio = (
        current["volume"] / average_volume
    )

    previous_volume = previous["volume"]

    acceleration = (
        current["volume"] / previous_volume
        if previous_volume > 0 else 0
    )

    dollar_volume = (
        current["volume"] * current["close"]
    )

    # ضغط الشراء والبيع التقديري
    candle_range = (
        current["high"] - current["low"]
    )

    if candle_range > 0:

        buying_pressure = (
            (2 * current["close"]
             - current["high"]
             - current["low"])
            / candle_range
        )

    else:
        buying_pressure = 0

    estimated_net_liquidity = (
        dollar_volume * buying_pressure
    )

    # الزخم السعري
    momentum = (
        (current["close"] / previous["close"] - 1)
        * 100
        if previous["close"] > 0 else 0
    )

    # قوة الحركة خلال 3 شموع
    three_candle_momentum = (
        (current["close"] / candles[-4]["close"] - 1)
        * 100
        if candles[-4]["close"] > 0 else 0
    )

    # اختراق أعلى قمة في آخر 10 شموع
    previous_high = max(
        c["high"] for c in candles[-11:-1]
    )

    breakout = current["close"] > previous_high

    # شروط اكتشاف النشاط
    abnormal_volume = (
        volume_ratio >= VOLUME_MULTIPLIER
    )

    positive_liquidity = (
        estimated_net_liquidity > 0
        and buying_pressure >= 0.15
    )

    positive_momentum = (
        momentum >= MIN_MOMENTUM
        and three_candle_momentum > 0
    )

    strong_dollar_volume = (
        dollar_volume >= MIN_DOLLAR_VOLUME
    )

    # النقاط
    score = 0

    if abnormal_volume:
        score += 25

    if positive_liquidity:
        score += 25

    if positive_momentum:
        score += 20

    if acceleration >= 1.3:
        score += 10

    if breakout:
        score += 20

    if score < 50:
        return None

    return {
        "symbol": symbol,
        "price": price,
        "score": score,
        "volume_ratio": volume_ratio,
        "acceleration": acceleration,
        "dollar_volume": dollar_volume,
        "net_liquidity": estimated_net_liquidity,
        "momentum": momentum,
        "three_momentum": three_candle_momentum,
        "breakout": breakout,
        "abnormal_volume": abnormal_volume,
        "positive_liquidity": positive_liquidity,
        "positive_momentum": positive_momentum,
        "strong_dollar_volume": strong_dollar_volume,
        "candle_time": current["time"]
    }


# ==========================================
# 5 - فحص السهم
# ==========================================

def scan_stock(symbol):

    bars = get_stock_data(symbol)

    if not bars:
        return None

    candles = build_three_minute_candles(bars)

    return analyze_stock(symbol, candles)


# ==========================================
# 6 - إرسال تنبيه تيليجرام
# ==========================================

def send_telegram(message):

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:

        print("إعدادات تيليجرام غير مكتملة")
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    try:

        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=REQUEST_TIMEOUT
        )

        response.raise_for_status()
        return True

    except Exception as error:

        print("خطأ إرسال تيليجرام:", error)
        return False


# ==========================================
# 7 - ترتيب أقوى الأسهم وإرسال النتائج
# ==========================================

def send_results(results):

    results.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    if not results:
        print("لا توجد إشارات مستوفية للشروط")
        return

    # إرسال أفضل 15 نتيجة في كل رسالة
    for start in range(0, len(results), 15):

        batch = results[start:start + 15]

        lines = [
            "🔎 صياد السيولة",
            "📊 ناسداك | شموع 3 دقائق",
            "━━━━━━━━━━━━━━"
        ]

        for stock in batch:

            lines.extend([
                f"📌 {stock['symbol']}",
                f"💵 السعر: ${stock['price']:.4f}",
                f"⭐ قوة الإشارة: {stock['score']}/100",
                f"📊 الفوليوم: {stock['volume_ratio']:.2f}x",
                f"⚡ تسارع الفوليوم: {stock['acceleration']:.2f}x",
                f"💰 قيمة التداول: ${stock['dollar_volume']:,.0f}",
                f"💧 صافي السيولة التقديري: ${stock['net_liquidity']:,.0f}",
                f"🚀 الزخم: {stock['momentum']:.2f}%",
                f"📈 زخم 3 شموع: {stock['three_momentum']:.2f}%",
                f"🎯 اختراق: {'نعم' if stock['breakout'] else 'لا'}",
                f"🕒 {stock['candle_time'].strftime('%H:%M:%S ET')}",
                "━━━━━━━━━━━━━━"
            ])

        send_telegram("\n".join(lines))


# ==========================================
# 8 - التشغيل الرئيسي
# ==========================================

def main():

    print("بدء تشغيل صياد السيولة")
    print("السوق: NASDAQ")
    print("نطاق السعر: $0.01 - $30")
    print("الإطار: 3 دقائق")

    symbols = get_nasdaq_symbols()

    print(f"عدد الأسهم المؤهلة سعرياً: {len(symbols)}")

    if not symbols:
        print("تعذر جلب قائمة الأسهم")
        return

    results = []
    completed = 0

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(scan_stock, symbol): symbol
            for symbol in symbols
        }

        for future in as_completed(futures):

            completed += 1

            try:
                result = future.result()

                if result:
                    results.append(result)

            except Exception as error:
                print("خطأ تحليل:", error)

            if completed % 100 == 0:
                print(
                    f"تم فحص {completed}/{len(symbols)}"
                )

    print(f"إجمالي الإشارات: {len(results)}")

    send_results(results)

    print("انتهى الفحص")


if __name__ == "__main__":
    main()
