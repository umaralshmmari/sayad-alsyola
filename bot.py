
import os
import re
import time
import requests

from datetime import datetime, timedelta, time as dt_time
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed

# ==========================================
# صيّاد السيولة V2
# NASDAQ ONLY
# ==========================================

NY = ZoneInfo("America/New_York")

NASDAQ_LIST_URL = (
    "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
)

BASE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"

HEADERS = {"User-Agent": "Mozilla/5.0"}

# إعدادات الفحص
BATCH_SIZE = 100
MAX_WORKERS = 4
TOP_RESULTS = 10

CHART_INTERVAL = "5m"
CHART_RANGE = "10d"

# شروط المراقبة المبكرة
WATCH_RELATIVE = 1.5
WATCH_ACCELERATION = 1.3

# شروط دخول السيولة
ENTRY_RELATIVE = 2.0
ENTRY_ACCELERATION = 1.5
ENTRY_BUY_PERCENT = 56

# شروط احتمال الاختراق
BREAKOUT_RELATIVE = 2.5
BREAKOUT_ACCELERATION = 1.5
BREAKOUT_BUY_PERCENT = 60

EXCLUDED_TERMS = re.compile(
    r"\b(WARRANT|RIGHT|UNIT|PREFERRED|DEPOSITARY|"
    r"DEBENTURE|BOND|ETF|FUND|TRUST|INDEX|ETN|"
    r"NEXTSHARES|SUBSCRIPTION)\b",
    re.IGNORECASE
)


# ==========================================
# تحميل أسهم ناسداك
# ==========================================

def get_nasdaq_symbols():

    try:
        response = requests.get(
            NASDAQ_LIST_URL,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        symbols = set()

        for line in response.text.splitlines():

            if not line or line.startswith("File Creation"):
                continue

            parts = line.split("|")

            if len(parts) < 8 or parts[0] == "Symbol":
                continue

            symbol = parts[0].strip().upper()
            security_name = parts[1].strip().upper()

            test_issue = parts[3].strip().upper()
            is_etf = parts[6].strip().upper()

            if not symbol or not security_name:
                continue

            if test_issue == "Y" or is_etf == "Y":
                continue

            if EXCLUDED_TERMS.search(security_name):
                continue

            if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
                continue

            symbols.add(symbol)

        result = sorted(symbols)

        print("عدد الأسهم المحملة:", len(result))

        return result

    except Exception as error:

        print("خطأ تحميل قائمة ناسداك:", error)

        return []


# ==========================================
# جلب بيانات Yahoo Finance
# ==========================================

def yahoo_symbol(symbol):
    return symbol.replace(".", "-")


def get_data(symbol):

    url = BASE_URL + yahoo_symbol(symbol)

    params = {
        "interval": CHART_INTERVAL,
        "range": CHART_RANGE,
        "events": "history",
        "includePrePost": "false"
    }

    for attempt in range(3):

        try:

            response = requests.get(
                url,
                params=params,
                headers=HEADERS,
                timeout=20
            )

            if response.status_code == 429:
                time.sleep(2 ** (attempt + 1))
                continue

            response.raise_for_status()

            data = response.json()

            results = data.get("chart", {}).get("result")

            if not results:
                return None

            return results[0]

        except Exception as error:

            print(f"تعذر جلب {symbol}: {error}")

            time.sleep(1)

    return None


# ==========================================
# تحليل السهم والسيولة
# ==========================================

def analyze(symbol, now):

    data = get_data(symbol)

    if not data:
        return None

    try:

        timestamps = data.get("timestamp", [])

        quote = data["indicators"]["quote"][0]

        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        sessions = {}

        for i, stamp in enumerate(timestamps):

            if i >= len(volumes):
                continue

            if (
                opens[i] is None
                or highs[i] is None
                or lows[i] is None
                or closes[i] is None
                or volumes[i] is None
            ):
                continue

            candle_time = datetime.fromtimestamp(stamp, NY)

            candle_end = candle_time + timedelta(minutes=5)

            # جلسة التداول العادية فقط
            if not (
                dt_time(9, 30) <= candle_time.time() < dt_time(16, 0)
            ):
                continue

            # تجاهل الشمعة غير المكتملة
            if candle_end > now:
                continue

            volume = float(volumes[i])

            if volume <= 0:
                continue

            day = candle_time.date()

            sessions.setdefault(day, []).append({
                "time": candle_time,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": volume
            })

        today = now.date()

        if today not in sessions:
            return None

        today_bars = sessions[today]

        # ست شموع مكتملة على الأقل
        if len(today_bars) < 6:
            return None

        latest = today_bars[-1]

        latest_time = latest["time"].time()

        # مقارنة الحجم التراكمي بنفس توقيت الأيام السابقة
        previous_dates = sorted(
            [d for d in sessions if d < today],
            reverse=True
        )[:4]

        historical_volumes = []

        for day in previous_dates:

            total = sum(
                bar["volume"]
                for bar in sessions[day]
                if bar["time"].time() <= latest_time
            )

            if total > 0:
                historical_volumes.append(total)

        if len(historical_volumes) < 2:
            return None

        today_volume = sum(
            bar["volume"] for bar in today_bars
        )

        average_volume = (
            sum(historical_volumes) / len(historical_volumes)
        )

        if average_volume <= 0:
            return None

        relative_volume = today_volume / average_volume

        # حساب تسارع الحجم
        candle_volumes = [
            bar["volume"] for bar in today_bars
        ]

        recent_volumes = candle_volumes[-2:]
        previous_volumes = candle_volumes[-6:-2]

        if not previous_volumes:
            return None

        recent_average = (
            sum(recent_volumes) / len(recent_volumes)
        )

        previous_average = (
            sum(previous_volumes) / len(previous_volumes)
        )

        if previous_average <= 0:
            return None

        acceleration = recent_average / previous_average

        # تقدير ضغط الشراء والبيع بالدولار
        buy_flow = 0.0
        sell_flow = 0.0

        for bar in today_bars:

            price_range = bar["high"] - bar["low"]

            if price_range > 0:

                buy_ratio = (
                    (bar["close"] - bar["low"]) / price_range
                )

                buy_ratio = max(0.0, min(1.0, buy_ratio))

            else:
                buy_ratio = 0.5

            sell_ratio = 1 - buy_ratio

            traded_value = bar["volume"] * bar["close"]

            buy_flow += traded_value * buy_ratio

            sell_flow += traded_value * sell_ratio

        total_flow = buy_flow + sell_flow

        if total_flow <= 0:
            return None

        net_flow = buy_flow - sell_flow

        buy_percent = buy_flow / total_flow * 100

        # حركة السعر
        last_price = latest["close"]

        reference_price = today_bars[-4]["close"]

        if reference_price <= 0:
            return None

        price_change = (
            (last_price / reference_price) - 1
        ) * 100

        moving_average = sum(
            bar["close"] for bar in today_bars[-5:]
        ) / min(5, len(today_bars))

        # ==================================
        # تصنيف الإشارة
        # ==================================

        signal = None
        signal_level = 0

        # المرحلة الأولى
        if (
            relative_volume >= WATCH_RELATIVE
            and acceleration >= WATCH_ACCELERATION
        ):

            signal = "مراقبة مبكرة"
            signal_level = 1

        # المرحلة الثانية
        if (
            relative_volume >= ENTRY_RELATIVE
            and acceleration >= ENTRY_ACCELERATION
            and buy_percent >= ENTRY_BUY_PERCENT
            and net_flow > 0
            and price_change >= -0.15
            and last_price >= moving_average * 0.995
        ):

            signal = "دخول سيولة"
            signal_level = 2

        # المرحلة الثالثة
        if (
            relative_volume >= BREAKOUT_RELATIVE
            and acceleration >= BREAKOUT_ACCELERATION
            and buy_percent >= BREAKOUT_BUY_PERCENT
            and net_flow > 0
            and price_change >= 0.25
            and last_price >= moving_average
        ):

            signal = "احتمال اختراق"
            signal_level = 3

        if signal is None:
            return None

        return {
            "symbol": symbol,
            "price": last_price,
            "volume": today_volume,
            "relative": relative_volume,
            "acceleration": acceleration,
            "buy_flow": buy_flow,
            "sell_flow": sell_flow,
            "net_flow": net_flow,
            "buy_percent": buy_percent,
            "price_change": price_change,
            "signal": signal,
            "level": signal_level
        }

    except Exception as error:

        print(f"خطأ تحليل {symbol}: {error}")

        return None


# ==========================================
# توزيع الأسهم على دفعات
# ==========================================

def get_scan_batch(symbols, now):

    if not symbols:
        return []

    total_batches = (
        len(symbols) + BATCH_SIZE - 1
    ) // BATCH_SIZE

    minutes_since_open = (
        now.hour * 60 + now.minute
    ) - (9 * 60 + 30)

    market_slot = max(0, minutes_since_open // 15)

    market_slot = min(market_slot, 25)

    # تدوير الدفعات عبر أيام التداول
    trading_day = now.date().toordinal()

    batch_number = (
        trading_day * 26 + market_slot
    ) % total_batches

    start = batch_number * BATCH_SIZE

    end = start + BATCH_SIZE

    selected = symbols[start:end]

    print(
        f"الدفعة {batch_number + 1} من {total_batches}"
    )

    print("عدد الأسهم في الدفعة:", len(selected))

    return selected


# ==========================================
# إرسال تيليجرام
# ==========================================

def send_telegram(message):

    token = os.getenv("TELEGRAM_BOT_TOKEN")

    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:

        print("بيانات تيليجرام غير موجودة.")

        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    try:

        response = requests.post(
            url,
            data={
                "chat_id": chat_id,
                "text": message
            },
            timeout=20
        )

        response.raise_for_status()

        print("تم إرسال التنبيه إلى تيليجرام.")

    except Exception as error:

        print("تعذر إرسال رسالة تيليجرام:", error)


# ==========================================
# تجهيز رسالة التنبيه
# ==========================================

def build_message(results):

    lines = [
        "🎯 صيّاد السيولة V2",
        "📊 فحص أسهم ناسداك",
        "━━━━━━━━━━━━━━"
    ]

    for item in results:

        lines.extend([
            f"🔹 {item['symbol']} - {item['signal']}",
            f"السعر: ${item['price']:.4f}",
            f"الحجم النسبي: {item['relative']:.2f}x",
            f"تسارع الحجم: {item['acceleration']:.2f}x",
            f"ضغط الشراء التقديري: {item['buy_percent']:.1f}%",
            f"صافي السيولة التقديري: ${item['net_flow']:,.0f}",
            f"تغير السعر: {item['price_change']:.2f}%",
            "━━━━━━━━━━━━━━"
        ])

    lines.append(
        "⚠️ السيولة تقديرية وليست تدفقات شراء وبيع فعلية."
    )

    lines.append(
        "مصدر البيانات: Yahoo Finance."
    )

    lines.append(
        "الفحص دوري وقد تتأخر البيانات."
    )

    return "\n".join(lines)


# ==========================================
# التشغيل الرئيسي
# ==========================================

def main():

    now = datetime.now(NY)

    print("=" * 45)
    print("صيّاد السيولة V2")
    print("NASDAQ ONLY")
    print("=" * 45)

    print("التوقيت الأمريكي:", now.strftime("%Y-%m-%d %H:%M"))

    # أيام الأسبوع فقط
    if now.weekday() >= 5:

        print("السوق مغلق: عطلة نهاية الأسبوع.")

        return

    # ساعات التداول العادية
    if not (
        dt_time(9, 30) <= now.time() < dt_time(16, 0)
    ):

        print("السوق خارج ساعات التداول.")

        return

    symbols = get_nasdaq_symbols()

    if not symbols:

        print("لم يتم تحميل قائمة الأسهم.")

        return

    batch = get_scan_batch(symbols, now)

    if not batch:

        print("لا توجد أسهم للفحص.")

        return

    results = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:

        futures = {
            executor.submit(analyze, symbol, now): symbol
            for symbol in batch
        }

        for future in as_completed(futures):

            try:

                result = future.result()

                if result:
                    results.append(result)

            except Exception as error:

                print(
                    "خطأ فحص",
                    futures[future],
                    error
                )

    results.sort(
        key=lambda x: (
            x["level"],
            x["relative"],
            x["acceleration"],
            x["net_flow"]
        ),
        reverse=True
    )

    print("\nعدد الإشارات:", len(results))

    if not results:

        print("لا توجد إشارات مطابقة حاليًا.")

        return

    print("\n===== أفضل الإشارات =====")

    for item in results[:TOP_RESULTS]:

        print(
            item["symbol"],
            item["signal"],
            f"النشاط: {item['relative']:.2f}x"
        )

    message = build_message(results[:TOP_RESULTS])

    send_telegram(message)

    print("\nانتهى الفحص.")
    print("مصدر البيانات: Yahoo Finance")


if __name__ == "__main__":
    main()
