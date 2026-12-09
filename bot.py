
"""
GOLD & FOREX SIGNAL BOT
GitHub Actions + Telegram
Timeframe: M15
Signals: BUY / SELL
Indicators: EMA, RSI, ADX, ATR
"""

import os
import json
import math
import time
import urllib.parse
import urllib.request
import urllib.error

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd


# ================= SETTINGS =================

TG_TOKEN = os.getenv("TG_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "").strip()

TEST_MODE = os.getenv("TEST_MODE", "0") == "1"

ACCOUNT_BALANCE_USD = 100.0
RISK_PERCENT = 0.5

LOT_MIN = 0.01
LOT_STEP = 0.01
MAX_LOT = 0.50

SYMBOLS = [
    {
        "name": "EURUSD",
        "yahoo": "EURUSD=X",
        "contract": 100000,
        "pip": 0.0001,
        "digits": 5
    },
    {
        "name": "GBPUSD",
        "yahoo": "GBPUSD=X",
        "contract": 100000,
        "pip": 0.0001,
        "digits": 5
    },
    {
        "name": "XAUUSD",
        "yahoo": "GC=F",
        "contract": 100,
        "pip": 1.0,
        "digits": 2
    }
]

TF_INTERVAL = "15m"
TF_MIN = 15
TF_RANGE = "30d"

HTF_INTERVAL = "60m"
HTF_MIN = 60
HTF_RANGE = "3mo"

EMA_FAST = 20
EMA_SLOW = 50
EMA_TREND = 200

RSI_PERIOD = 14
ADX_PERIOD = 14
ATR_PERIOD = 14

ADX_MIN = 20
BREAKOUT_BARS = 20

ATR_SL_MULT = 1.5
RR = 1.5

MIN_SCORE = 3

LOT_MULT = {
    3: 0.75,
    4: 1.0,
    5: 1.5
}

TRADE_HOURS_UTC = (7, 20)
MAX_BAR_AGE_MIN = 40

STATE_FILE = "state.json"

# =============================================


def log(message):
    now = datetime.now(timezone.utc)
    print(now.strftime("%H:%M:%S"), "|", message, flush=True)


# =============== TELEGRAM ===================

def send_telegram(message):

    if not TG_TOKEN:
        log("ХАТО: TG_TOKEN дар GitHub Secrets нест")
        return False

    if not TG_CHAT_ID:
        log("ХАТО: TG_CHAT_ID дар GitHub Secrets нест")
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TG_TOKEN}/sendMessage"
    )

    data = urllib.parse.urlencode({
        "chat_id": TG_CHAT_ID,
        "text": message
    }).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "Python Signal Bot"}
    )

    try:
        with urllib.request.urlopen(request, timeout=20) as response:

            result = json.loads(
                response.read().decode("utf-8")
            )

        if result.get("ok") is True:
            log("Telegram: Паём фиристода шуд ✅")
            return True

        log("Telegram API хато: " + str(result))
        return False

    except urllib.error.HTTPError as error:

        details = error.read().decode(
            "utf-8", errors="replace"
        )

        log(
            f"Telegram HTTP {error.code}: {details}"
        )

        return False

    except urllib.error.URLError as error:

        log(f"Telegram Network Error: {error.reason}")
        return False

    except Exception as error:

        log(
            f"Telegram Error: {type(error).__name__}: {error}"
        )

        return False


# =============== YAHOO DATA ==================

def parse_chart(data):

    result = data["chart"]["result"]

    if not result:
        raise ValueError("Yahoo маълумот надод")

    chart = result[0]

    timestamps = chart.get("timestamp")

    if not timestamps:
        raise ValueError("Timestamp холӣ аст")

    quote = chart["indicators"]["quote"][0]

    df = pd.DataFrame({
        "time": pd.to_datetime(
            timestamps, unit="s", utc=True
        ),
        "open": quote["open"],
        "high": quote["high"],
        "low": quote["low"],
        "close": quote["close"]
    })

    return (
        df.replace([np.inf, -np.inf], np.nan)
        .dropna()
        .reset_index(drop=True)
    )


def fetch(symbol, interval, period):

    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + urllib.parse.quote(symbol)
        + f"?interval={interval}&range={period}"
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    for attempt in range(3):

        try:

            with urllib.request.urlopen(
                request, timeout=20
            ) as response:

                data = json.loads(
                    response.read().decode("utf-8")
                )

            if data.get("chart", {}).get("error"):
                raise ValueError(
                    str(data["chart"]["error"])
                )

            return parse_chart(data)

        except Exception as error:

            log(
                f"Yahoo {symbol}: "
                f"{type(error).__name__}: {error}"
            )

            time.sleep(3)

    return None


# =============== INDICATORS ==================

def ema(series, period):

    return series.ewm(
        span=period,
        adjust=False
    ).mean()


def atr(df, period):

    previous = df["close"].shift(1)

    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - previous).abs(),
        (df["low"] - previous).abs()
    ], axis=1).max(axis=1)

    return tr.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()


def rsi(series, period):

    delta = series.diff()

    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    avg_loss = loss.ewm(
        alpha=1 / period,
        adjust=False
    ).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)

    return (
        100 - (100 / (1 + rs))
    ).fillna(50)


def adx(df, period):

    up = df["high"].diff()
    down = -df["low"].diff()

    plus_dm = pd.Series(
        np.where(
            (up > down) & (up > 0),
            up, 0.0
        ),
        index=df.index
    )

    minus_dm = pd.Series(
        np.where(
            (down > up) & (down > 0),
            down, 0.0
        ),
        index=df.index
    )

    average_atr = atr(df, period)

    plus_di = (
        100 * plus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / average_atr
    )

    minus_di = (
        100 * minus_dm.ewm(
            alpha=1 / period,
            adjust=False
        ).mean() / average_atr
    )

    denominator = (plus_di + minus_di).replace(0, np.nan)

    dx = (
        100 * (plus_di - minus_di).abs()
        / denominator
    )

    return dx.ewm(
        alpha=1 / period,
        adjust=False
    ).mean().fillna(0)


# =============== PREPARE DATA ================

def prepare(df, minutes, now):

    if df is None or df.empty:
        return None

    df = df.copy()

    # Танҳо шамъҳои пӯшида
    df = df[
        df["time"] + timedelta(minutes=minutes) <= now
    ].reset_index(drop=True)

    if len(df) < EMA_TREND + 30:
        return None

    df["ema_fast"] = ema(df["close"], EMA_FAST)
    df["ema_slow"] = ema(df["close"], EMA_SLOW)
    df["ema_trend"] = ema(df["close"], EMA_TREND)

    df["ema_htf"] = ema(df["close"], 50)

    df["rsi"] = rsi(df["close"], RSI_PERIOD)
    df["adx"] = adx(df, ADX_PERIOD)
    df["atr"] = atr(df, ATR_PERIOD)

    df = df.replace(
        [np.inf, -np.inf], np.nan
    )

    return df.dropna().reset_index(drop=True)


# =============== SIGNAL ANALYSIS =============

def analyze(df, htf):

    if df is None or htf is None:
        return None

    if len(df) < BREAKOUT_BARS + 2:
        return None

    if len(htf) < 2:
        return None

    current = df.iloc[-1]
    previous = df.iloc[-2]

    higher = htf.iloc[-1]

    window = df.iloc[
        -1 - BREAKOUT_BARS:-1
    ]

    buy = []
    sell = []

    # EMA crossover
    if (
        previous["ema_fast"] <= previous["ema_slow"]
        and current["ema_fast"] > current["ema_slow"]
    ):
        buy.append("EMA crossover")

    if (
        previous["ema_fast"] >= previous["ema_slow"]
        and current["ema_fast"] < current["ema_slow"]
    ):
        sell.append("EMA crossover")

    # Breakout
    if current["close"] > window["high"].max():
        buy.append("Breakout")

    if current["close"] < window["low"].min():
        sell.append("Breakout")

    # Як самт интихоб мешавад
    if buy and not sell:
        direction = "BUY"
        reasons = buy

    elif sell and not buy:
        direction = "SELL"
        reasons = sell

    else:
        return None

    score = 1

    if direction == "BUY":

        if current["close"] > current["ema_trend"]:
            score += 1
            reasons.append("EMA200 trend")

        if 50 <= current["rsi"] <= 70:
            score += 1
            reasons.append("RSI confirmation")

        if higher["close"] > higher["ema_htf"]:
            score += 1
            reasons.append("H1 uptrend")

    else:

        if current["close"] < current["ema_trend"]:
            score += 1
            reasons.append("EMA200 trend")

        if 30 <= current["rsi"] <= 50:
            score += 1
            reasons.append("RSI confirmation")

        if higher["close"] < higher["ema_htf"]:
            score += 1
            reasons.append("H1 downtrend")

    if current["adx"] >= ADX_MIN:
        score += 1
        reasons.append("ADX strong")

    return direction, score, reasons


# =============== LOT CALCULATION =============

def calc_lot(sl_distance, contract, multiplier):

    if sl_distance <= 0:
        return LOT_MIN, 0, 0

    wanted_risk = (
        ACCOUNT_BALANCE_USD
        * RISK_PERCENT / 100
        * multiplier
    )

    loss_per_lot = sl_distance * contract

    raw_lot = wanted_risk / loss_per_lot

    steps = math.floor(
        raw_lot / LOT_STEP + 1e-9
    )

    lot = steps * LOT_STEP

    lot = max(
        LOT_MIN,
        min(lot, MAX_LOT)
    )

    lot = round(lot, 2)

    actual_risk = lot * loss_per_lot

    return lot, actual_risk, wanted_risk


# =============== BUILD SIGNAL ================

def build_message(
    symbol,
    direction,
    score,
    reasons,
    price,
    atr_value
):

    digits = symbol["digits"]

    sl_distance = atr_value * ATR_SL_MULT
    tp_distance = sl_distance * RR

    if direction == "BUY":

        sl = price - sl_distance
        tp = price + tp_distance

    else:

        sl = price + sl_distance
        tp = price - tp_distance

    multiplier = LOT_MULT.get(score, 1.0)

    lot, actual_risk, wanted_risk = calc_lot(
        sl_distance,
        symbol["contract"],
        multiplier
    )

    icon = "🟢" if direction == "BUY" else "🔴"

    message = (
        f"{icon} {direction} SIGNAL\n"
        f"━━━━━━━━━━━━━━\n"
        f"Symbol: {symbol['name']}\n"
        f"Timeframe: M15\n"
        f"Strength: {score}/5 ⭐\n"
        f"Reasons: {', '.join(reasons)}\n"
        f"━━━━━━━━━━━━━━\n"
        f"Entry: {price:.{digits}f}\n"
        f"Stop Loss: {sl:.{digits}f}\n"
        f"Take Profit: {tp:.{digits}f}\n"
        f"SL distance: {sl_distance:.{digits}f}\n"
        f"TP distance: {tp_distance:.{digits}f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"LOT: {lot:.2f}\n"
        f"Estimated risk: ${actual_risk:.2f}\n"
        f"Target risk: ${wanted_risk:.2f}\n"
        f"━━━━━━━━━━━━━━\n"
        f"⚠️ Сигнал аз Yahoo Finance аст.\n"
        f"Нарх ва лотро бо брокери MT5 санҷед.\n"
        f"Бот савдоро худаш намекушояд."
    )

    if actual_risk > wanted_risk * 1.25:

        message += (
            "\n\n⚠️ ОГОҲӢ: Лоти минималӣ "
            "аз хатари мақсаднок зиёд аст. "
            "Ин савдоро гузаред."
        )

    return message


# =============== STATE ========================

def load_state():

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            state = json.load(file)

    except Exception:

        state = {}

    state.setdefault("bars", {})
    state.setdefault("heartbeat", "")

    return state


def save_state(state):

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            state,
            file,
            indent=2
        )


# =============== TEST =========================

def test_bot():

    lines = [
        "✅ SIGNAL BOT TEST",
        "Telegram connection test"
    ]

    for symbol in SYMBOLS:

        df = fetch(
            symbol["yahoo"],
            TF_INTERVAL,
            "5d"
        )

        if df is None or df.empty:

            lines.append(
                f"{symbol['name']}: DATA ERROR ❌"
            )

        else:

            price = df.iloc[-1]["close"]

            lines.append(
                f"{symbol['name']}: "
                f"{price:.{symbol['digits']}f} ✅"
            )

    send_telegram("\n".join(lines))


# =============== MAIN =========================

def main():

    log("Signal Bot started")

    if TEST_MODE:

        log("TEST MODE is ON")

        test_bot()

        return

    now = datetime.now(timezone.utc)

    state = load_state()

    for symbol in SYMBOLS:

        name = symbol["name"]

        log(f"Analyzing {name}")

        raw = fetch(
            symbol["yahoo"],
            TF_INTERVAL,
            TF_RANGE
        )

        df = prepare(
            raw,
            TF_MIN,
            now
        )

        if df is None:

            log(f"{name}: M15 data unavailable")
            continue

        current = df.iloc[-1]

        bar_key = current["time"].isoformat()

        if state["bars"].get(name) == bar_key:

            log(f"{name}: Already analyzed")
            continue

        bar_end = (
            current["time"]
            + timedelta(minutes=TF_MIN)
        )

        stale = (
            now - bar_end
            > timedelta(minutes=MAX_BAR_AGE_MIN)
        )

        off_hours = (
            TRADE_HOURS_UTC is not None
            and not (
                TRADE_HOURS_UTC[0]
                <= bar_end.hour
                < TRADE_HOURS_UTC[1]
            )
        )

        if stale or off_hours:

            state["bars"][name] = bar_key
            save_state(state)

            log(f"{name}: Outside trading time")
            continue

        htf_raw = fetch(
            symbol["yahoo"],
            HTF_INTERVAL,
            HTF_RANGE
        )

        htf = prepare(
            htf_raw,
            HTF_MIN,
            now
        )

        if htf is None:

            log(f"{name}: H1 data unavailable")
            continue

        result = analyze(df, htf)

        if result is None:

            state["bars"][name] = bar_key
            save_state(state)

            log(f"{name}: No signal")
            continue

        direction, score, reasons = result

        if score < MIN_SCORE:

            state["bars"][name] = bar_key
            save_state(state)

            log(f"{name}: Weak signal")
            continue

        if (
            pd.isna(current["atr"])
            or current["atr"] <= 0
        ):

            log(f"{name}: Invalid ATR")
            continue

        message = build_message(
            symbol,
            direction,
            score,
            reasons,
            float(current["close"]),
            float(current["atr"])
        )

        if send_telegram(message):

            log(
                f"SIGNAL SENT: {name} "
                f"{direction} score={score}"
            )

            state["bars"][name] = bar_key
            save_state(state)

        else:

            log(
                f"{name}: Telegram failed, "
                "will retry next run"
            )

    # Daily heartbeat
    today = now.strftime("%Y-%m-%d")

    if (
        state.get("heartbeat") != today
        and now.weekday() < 5
        and now.hour >= 7
    ):

        if send_telegram(
            "💓 Signal Bot имрӯз фаъол аст."
        ):

            state["heartbeat"] = today
            save_state(state)

    log("Bot finished successfully")


# =============== START ========================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        log(
            f"CRITICAL ERROR: "
            f"{type(error).__name__}: {error}"
        )

        raise
    
