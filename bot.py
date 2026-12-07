
import os
import re
import time
import requests
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

# ==========================================
# صياد السيولة - NASDAQ
# تحليل شموع 3 دقائق
# ==========================================

MIN_PRICE = 0.01
MAX_PRICE = 30.00

VOLUME_MULTIPLIER = 1.8
MIN_MOMENTUM = 0.15
MIN_DOLLAR_VOLUME = 10000
MIN_SCORE = 50

MAX_WORKERS = 20
REQUEST_TIMEOUT = 15

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*"
}


def get_json(url, params=None, retries=2):
    for attempt in range(retries + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers=HEADERS,
                timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            return response.json()
        except Exception:
            if attempt == retries:
                return None
            time.sleep(1 + attempt)
    return None


# ==========================================
# 1 - جلب أسهم ناسداك ضمن نطاق السعر
# ==========================================

def get_nasdaq_symbols():
    print("جاري تحميل قائمة أسهم NASDAQ...")

    symbols = []
    offset = 0
    limit = 5000

    while True:
        url = "https://api.nasdaq.com/api/screener/stocks"

        params = {
            "tableonly": "true",
            "limit": limit,
            "offset": offset,
            "exchange": "nasdaq",
            "download": "true"
        }

        payload = get_json(url, params)

        if not payload:
            print("تعذر تحميل قائمة ناسداك.")
            break

        data = payload.get("data") or {}
        rows = data.get("rows") or []

        if not rows:
            break

        for row in rows:
            symbol = str(row.get("symbol", "")).strip()
            price_text = str(row.get("lastsale", ""))

            price_text = re.sub(r"[^0-9.]", "", price_text)

            try:
                price = float(price_text)
            except (ValueError, TypeError):
                continue

            if (
                symbol
                and re.fullmatch(r"[A-Za-z0-9.-]+", symbol)
                and MIN_PRICE <= price <= MAX_PRICE
            ):
                symbols.append(symbol)

        print(f"تم تحميل {len(symbols)} سهم مؤهل حتى الآن")

        if len(rows) < limit:
            break

        offset += limit

    symbols = list(dict.fromkeys(symbols))

    print(f"إجمالي الأسهم المؤهلة سعرياً: {len(symbols)}")
    return symbols


# ==========================================
# 2 - جلب بيانات السهم من Yahoo Finance
# ==========================================

def get_stock_data(symbol):
    yahoo_symbol = symbol.replace(".", "-")

    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + yahoo_symbol
    )

    params = {
        "range": "1d",
        "interval": "1m",
        "includePrePost": "false"
    }

    payload = get_json(url, params)

    if not payload:
        return None

    try:
        result = payload["chart"]["result"][0]
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]

        opens = quote["open"]
        highs = quote["high"]
        lows = quote["low"]
        closes = quote["close"]
        volumes = quote["volume"]

        bars = []

        for i, timestamp in enumerate(timestamps):
            values = (
                opens[i],
                highs[i],
                lows[i],
                closes[i],
                volumes[i]
            )

            if any(value is None for value in values):
                continue

            bars.append({
                "time": timestamp,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": int(volumes[i])
            })

        return bars

    except (KeyError, IndexError, TypeError, ValueError):
        return None


# ==========================================
# 3 - تحويل شموع الدقيقة إلى 3 دقائق
# ==========================================

def build_three_minute_candles(bars):
    groups = {}

    for bar in bars:
        # استبعاد شمعة الدقيقة التي لم تكتمل
        if bar["time"] + 60 > time.time():
            continue

        bucket = bar["time"] // 180

        if bucket not in groups:
            groups[bucket] = {
                "time": bucket,
                "open": bar["open"],
                "high": bar["high"],
                "low": bar["low"],
                "close": bar["close"],
                "volume": bar["volume"]
            }
        else:
            candle = groups[bucket]
            candle["high"] = max(candle["high"], bar["high"])
            candle["low"] = min(candle["low"], bar["low"])
            candle["close"] = bar["close"]
            candle["volume"] += bar["volume"]

    candles = sorted(groups.values(), key=lambda x: x["time"])

    return candles


# ==========================================
# 4 - تحليل السيولة والزخم
# ==========================================

def analyze_stock(symbol, candles):
    if len(candles) < 22:
        return None

    latest = candles[-1]
    previous = candles[-2]
    history = candles[-22:-2]

    if not history:
        return None

    price = latest["close"]

    if not MIN_PRICE <= price <= MAX_PRICE:
        return None

    average_volume = sum(
        candle["volume"] for candle in history
    ) / len(history)

    if average_volume <= 0:
        return None

    volume_ratio = latest["volume"] / average_volume

    momentum = (
        (latest["close"] - previous["close"])
        / previous["close"]
    ) * 100 if previous["close"] else 0

    three_candle_momentum = (
        (latest["close"] - candles[-4]["close"])
        / candles[-4]["close"]
    ) * 100 if candles[-4]["close"] else 0

    candle_range = latest["high"] - latest["low"]

    if candle_range > 0:
        buying_pressure = (
            latest["close"] - latest["low"]
        ) / candle_range
    else:
        buying_pressure = 0.5

    dollar_volume = latest["close"] * latest["volume"]

    estimated_net_liquidity = (
        dollar_volume * ((buying_pressure * 2) - 1)
    )

    previous_high = max(
        candle["high"] for candle in candles[-12:-1]
    )

    breakout = latest["close"] > previous_high

    # شروط أساسية لتقليل الإشارات الضعيفة
    if volume_ratio < VOLUME_MULTIPLIER:
        return None

    if momentum < MIN_MOMENTUM:
        return None

    if dollar_volume < MIN_DOLLAR_VOLUME:
        return None

    if estimated_net_liquidity <= 0:
        return None

    # حساب قوة الإشارة
    score = 0

    score += min(volume_ratio * 12, 30)
    score += min(max(momentum, 0) * 12, 20)
    score += min(max(three_candle_momentum, 0) * 5, 15)
    score += buying_pressure * 15

    if breakout:
        score += 20

    score = min(round(score), 100)

    if score < MIN_SCORE:
        return None

    return {
        "symbol": symbol,
        "price": price,
        "score": score,
        "volume_ratio": volume_ratio,
        "momentum": momentum,
        "three_momentum": three_candle_momentum,
        "dollar_volume": dollar_volume,
        "net_liquidity": estimated_net_liquidity,
        "breakout": breakout
    }


# ==========================================
# 5 - فحص السهم
# ==========================================

def scan_stock(symbol):
    bars = get_stock_data(symbol)

    if not bars:
        return None

    candles = build_three_minute_candles(bars)

    if not candles:
        return None

    return analyze_stock(symbol, candles)


# ==========================================
# 6 - إرسال النتائج إلى تيليجرام
# ==========================================

def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("بيانات تيليجرام غير موجودة في Secrets.")
        return False

    url = (
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=20
        )

        response.raise_for_status()
        result = response.json()

        return result.get("ok", False)

    except Exception as error:
        print("خطأ إرسال تيليجرام:", error)
        return False


def send_results(results):
    if not results:
        print("لا توجد إشارات مطابقة حالياً.")
        return

    results.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    header = (
        "🔎 صياد السيولة\n"
        "🇺🇸 NASDAQ\n"
        "⏱ تحليل شموع 3 دقائق\n"
        f"🕒 {now}\n"
        f"📊 عدد الإشارات: {len(results)}\n"
        "━━━━━━━━━━━━━━\n"
    )

    messages = []
    current_message = header

    for item in results:
        breakout_text = "نعم 🚀" if item["breakout"] else "لا"

        block = (
            f"\n🔹 {item['symbol']}\n"
            f"💵 السعر: ${item['price']:.4f}\n"
            f"⭐ القوة: {item['score']}/100\n"
            f"📈 ارتفاع الحجم: {item['volume_ratio']:.2f}x\n"
            f"⚡ الزخم: {item['momentum']:.2f}%\n"
            f"📊 زخم 3 شموع: {item['three_momentum']:.2f}%\n"
            f"💰 قيمة التداول: ${item['dollar_volume']:,.0f}\n"
            f"💧 صافي السيولة التقديري: ${item['net_liquidity']:,.0f}\n"
            f"🚀 اختراق قمة سابقة: {breakout_text}\n"
            "━━━━━━━━━━━━━━\n"
        )

        if len(current_message) + len(block) > 3500:
            messages.append(current_message)
            current_message = header

        current_message += block

    if current_message != header:
        messages.append(current_message)

    for message in messages:
        send_telegram(message)
        time.sleep(1)


# ==========================================
# 7 - تشغيل الفحص
# ==========================================

def main():
    print("=" * 40)
    print("بدء تشغيل صياد السيولة")
    print("السوق: NASDAQ فقط")
    print("نطاق السعر: $0.01 - $30")
    print("الإطار: 3 دقائق")
    print("=" * 40)

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("تحذير: تأكد من إعداد أسرار تيليجرام في GitHub.")

    symbols = get_nasdaq_symbols()

    if not symbols:
        print("لم يتم العثور على أسهم. أوقف الفحص.")
        return

    results = []
    completed = 0
    failed = 0

    print(f"بدء تحليل {len(symbols)} سهم...")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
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
                failed += 1
                print("خطأ تحليل:", futures[future], error)

            if completed % 100 == 0:
                print(
                    f"تم فحص {completed}/{len(symbols)}"
                    f" | الإشارات: {len(results)}"
                    f" | الأخطاء: {failed}"
                )

    print("=" * 40)
    print(f"انتهى الفحص: {completed} سهم")
    print(f"الإشارات: {len(results)}")
    print(f"الأخطاء: {failed}")
    print("=" * 40)

    send_results(results)


if __name__ == "__main__":
    main()
