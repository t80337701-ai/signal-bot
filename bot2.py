"""
Боти сигналии КРИПТО + ТИЛЛО (BTCUSD, ETHUSD, XAUUSD) барои GitHub Actions
=====================================================
- Нархро аз Yahoo Finance мегирад (ройгон)
- Ҳар 15 дақиқа (аз рӯи workflow) шамъи пӯшидаро таҳлил мекунад
- Сигнал ёфт шавад, ба Telegram мефиристад: вуруд, Stop Loss, Take Profit ва ЛОТ
- Худаш савдо намекушояд. Шумо сигналро дар MT5 мегузоред.

Token ва chat id дар GitHub Secrets нигоҳ дошта мешаванд (TG_TOKEN, TG_CHAT_ID).
"""

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

# ===================== ТАНЗИМОТ =====================
TG_TOKEN = re.sub(r"[^0-9A-Za-z:_\-]", "", os.environ.get("TG_TOKEN", ""))   # ҳар чизи иловагиро тоза мекунад
TG_CHAT_ID = re.sub(r"[^0-9\-]", "", os.environ.get("TG_CHAT_ID", ""))
TEST_MODE = os.environ.get("TEST_MODE", "0") == "1"

# Балансатон ба ДОЛЛАР. Агар ҳисоби СЕНТ бошад, барои мисол 849 цент = 8.49 доллар.
ACCOUNT_BALANCE_USD = 100.0
RISK_PERCENT = 0.5               # хатар барои як савдо (% аз баланс)
LOT_MIN, LOT_STEP, MAX_LOT = 0.01, 0.01, 0.5

# contract = ҳаҷми як лот дар брокери шумо. Дар MT5 санҷед: ҷуфтро зер кунед → Specification → Contract size.
# lot_min = лоти ҳадди ақал дар брокери шумо (ҳамон Specification → Minimum volume).
SYMBOLS = [
    {"name": "BTCUSD", "yahoo": "BTC-USD", "contract": 1,   "pip": 1.0, "unit": "$", "digits": 2, "lot_min": 0.01},
    {"name": "ETHUSD", "yahoo": "ETH-USD", "contract": 1,   "pip": 1.0, "unit": "$", "digits": 2, "lot_min": 0.01},
    {"name": "XAUUSD", "yahoo": "GC=F",    "contract": 100, "pip": 1.0, "unit": "$", "digits": 2, "lot_min": 0.01},
]

TF_NAME, TF_INTERVAL, TF_MIN, TF_RANGE = "M15", "15m", 15, "30d"
HTF_INTERVAL, HTF_MIN, HTF_RANGE = "60m", 60, "3mo"

EMA_FAST, EMA_SLOW, EMA_TREND, HTF_EMA = 20, 50, 200, 50
RSI_PERIOD, ADX_PERIOD, ADX_MIN, ATR_PERIOD = 14, 14, 20, 14
BREAKOUT_BARS = 20

ATR_SL_MULT = 1.5                # SL = 1.5 × ATR
RR = 1.5                         # TP = 1.5 × SL

MIN_SCORE = 3
LOT_MULT = {3: 0.75, 4: 1.0, 5: 1.5}

TRADE_HOURS_UTC = None           # крипто 24/7 кор мекунад
SIGNAL_MAX_AGE_MIN = 60          # сигнали аз 60 дақиқа кӯҳна нафиристода мешавад
MAX_CATCHUP_BARS = 4             # агар иҷро дер шуд, то 4 шамъи гузаштаро низ месанҷад
LATE_AGE_MIN = 20                # сигнал аз 20 дақиқа кӯҳна бошад, «дер расид» менависад
LATE_PROGRESS = 0.30             # нарх аллакай 30% роҳи ба TP расида бошад, «ДЕР ШУД» менависад
STATE_FILE = "state2.json"
# =====================================================


def log(msg):
    print(datetime.now(timezone.utc).strftime("%H:%M:%S"), "|", msg, flush=True)


# ---------- Telegram ----------
def send_telegram(text):
    if not TG_TOKEN or not TG_CHAT_ID:
        log("[Telegram танзим нашудааст] " + text.replace("\n", " | "))
        return False
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": TG_CHAT_ID, "text": text}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15)
        return True
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except Exception:
            desc = ""
        log(f"Хатогии Telegram: HTTP {e.code} {desc}")   # token-ро чоп намекунем
        return False
    except Exception as e:
        log(f"Хатогии Telegram: {type(e).__name__}")
        return False


# ---------- Маълумот ----------
def parse_chart(data):
    res = data["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({
        "time": pd.to_datetime(res["timestamp"], unit="s", utc=True),
        "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
    })
    return df.dropna().reset_index(drop=True)


def fetch(yahoo_symbol, interval, rng):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(yahoo_symbol)}?interval={interval}&range={rng}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return parse_chart(json.load(r))
        except Exception as e:
            log(f"Хатогии маълумот {yahoo_symbol}: {type(e).__name__}")
            time.sleep(3)
    return None


# ---------- Индикаторҳо ----------
def ema(s, p):
    return s.ewm(span=p, adjust=False).mean()


def atr(df, p):
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(),
                    (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / p, adjust=False).mean()


def rsi(s, p):
    d = s.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / p, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / p, adjust=False).mean()
    return (100 - 100 / (1 + gain / loss.replace(0, np.nan))).fillna(100)


def adx(df, p):
    up, down = df["high"].diff(), -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    a = atr(df, p)
    pdi = 100 * plus_dm.ewm(alpha=1 / p, adjust=False).mean() / a
    mdi = 100 * minus_dm.ewm(alpha=1 / p, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi)
    return dx.ewm(alpha=1 / p, adjust=False).mean()


def prepare(df, minutes, now):
    """Фақат шамъҳои пӯшидаро мемонад ва индикаторҳоро ҳисоб мекунад."""
    if df is None:
        return None
    df = df[df["time"] + timedelta(minutes=minutes) <= now].reset_index(drop=True)
    if len(df) < EMA_TREND + 30:
        return None
    df["ema_fast"] = ema(df["close"], EMA_FAST)
    df["ema_slow"] = ema(df["close"], EMA_SLOW)
    df["ema_trend"] = ema(df["close"], EMA_TREND)
    df["ema_htf"] = ema(df["close"], HTF_EMA)
    df["rsi"] = rsi(df["close"], RSI_PERIOD)
    df["adx"] = adx(df, ATR_PERIOD)
    df["atr"] = atr(df, ATR_PERIOD)
    return df


# ---------- Таҳлил ----------
def analyze(df, htf):
    """Шамъи охирини пӯшида = df.iloc[-1]. Баргардонад (самт, хол, сабабҳо) ё None."""
    cur, prev = df.iloc[-1], df.iloc[-2]
    window = df.iloc[-1 - BREAKOUT_BARS:-1]

    buy, sell = [], []
    if prev["ema_fast"] <= prev["ema_slow"] and cur["ema_fast"] > cur["ema_slow"]:
        buy.append("EMA убур")
    if prev["ema_fast"] >= prev["ema_slow"] and cur["ema_fast"] < cur["ema_slow"]:
        sell.append("EMA убур")
    if cur["close"] > window["high"].max():
        buy.append("Breakout")
    if cur["close"] < window["low"].min():
        sell.append("Breakout")

    if buy:
        direction, reasons = "BUY", buy
    elif sell:
        direction, reasons = "SELL", sell
    else:
        return None

    score = 1
    h = htf.iloc[-1]
    if direction == "BUY":
        if cur["close"] > cur["ema_trend"]:
            score += 1; reasons.append("болои EMA200")
        if 50 <= cur["rsi"] <= 70:
            score += 1; reasons.append("RSI тасдиқ")
        if h["close"] > h["ema_htf"]:
            score += 1; reasons.append("тренди H1 боло")
    else:
        if cur["close"] < cur["ema_trend"]:
            score += 1; reasons.append("поёни EMA200")
        if 30 <= cur["rsi"] <= 50:
            score += 1; reasons.append("RSI тасдиқ")
        if h["close"] < h["ema_htf"]:
            score += 1; reasons.append("тренди H1 поён")
    if cur["adx"] >= ADX_MIN:
        score += 1; reasons.append("ADX қавӣ")
    return direction, score, reasons


# ---------- Лот ----------
def calc_lot(sl_dist, contract, mult, lot_min):
    risk = ACCOUNT_BALANCE_USD * RISK_PERCENT / 100.0 * mult
    loss_per_lot = sl_dist * contract
    lot = math.floor(risk / loss_per_lot / LOT_STEP) * LOT_STEP
    lot = round(max(lot_min, min(lot, MAX_LOT)), 2)
    return lot, lot * loss_per_lot, risk


def build_message(sym, direction, score, reasons, price, atr_value, age_min=0, current=None):
    d = sym["digits"]
    sl_dist = atr_value * ATR_SL_MULT
    tp_dist = sl_dist * RR
    if direction == "BUY":
        sl, tp = price - sl_dist, price + tp_dist
    else:
        sl, tp = price + sl_dist, price - tp_dist

    lot, real_risk, wanted = calc_lot(sl_dist, sym["contract"], LOT_MULT.get(score, 1.0), sym.get("lot_min", LOT_MIN))
    icon = "🟢" if direction == "BUY" else "🔴"
    pip, unit = sym["pip"], sym["unit"]

    text = (f"{icon} {direction} | {sym['name']} | {TF_NAME}\n"
            f"Қувват: {score}/5 {'⭐' * score}\n"
            f"Сабаб: {', '.join(reasons)}\n"
            f"Вуруд (тақрибан): {price:.{d}f}\n"
            f"Stop Loss: {sl:.{d}f} ({sl_dist / pip:.1f} {unit})\n"
            f"Take Profit: {tp:.{d}f} ({tp_dist / pip:.1f} {unit})\n"
            f"Лот: {lot} (хатар ≈ ${real_risk:.2f})\n"
            f"⚠️ Нарх аз Yahoo аст. Дар MT5 SL ва TP-ро бо ҳамин МАСОФА аз нархи воқеӣ гузоред.")
    moved = 0.0
    if current is not None:
        moved = (current - price) if direction == "BUY" else (price - current)
        if moved <= -sl_dist:
            return None                                 # нарх аллакай аз SL гузаштааст
    progress = moved / tp_dist if tp_dist else 0.0
    text += f"\n⏱ Сигнал {int(age_min)} дақиқа пеш (шамъ пӯшид)."
    if current is not None:
        text += f"\nНархи ҳозираи Yahoo: {current:.{d}f} ({progress * 100:+.0f}% ба TP)"
    if progress >= LATE_PROGRESS:
        text = "⏳ ДЕР ШУД: нарх аллакай ба TP наздик шудааст. Ин сигналро гузаред.\n\n" + text
    elif age_min > LATE_AGE_MIN:
        text = "⚠️ Сигнал дер расид. Пеш аз вуруд нархи MT5-ро бо «Вуруд» муқоиса кунед.\n\n" + text
    if real_risk > wanted * 3:
        text += "\n⚠️ Баланс барои ин ҷуфт хурд аст: лоти ҳадди ақал хатарро зиёд мекунад. Ин сигналро гузаред ё лотро ҳисоб кунед."
    return text


# ---------- Ҳолат (барои такрор накардани сигнал) ----------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("bars", {})
    return st


def save_state(st):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)


# ---------- Барнома ----------
def main():
    now = datetime.now(timezone.utc)
    state = load_state()

    if TEST_MODE:
        lines = ["✅ Бот кор мекунад! Санҷиш:"]
        for s in SYMBOLS:
            raw = fetch(s["yahoo"], TF_INTERVAL, "5d")
            if raw is None or raw.empty:
                lines.append(f"{s['name']}: маълумот нагирифта шуд ❌")
            else:
                lines.append(f"{s['name']}: {raw.iloc[-1]['close']:.{s['digits']}f} ✅")
        send_telegram("\n".join(lines))
        save_state(state)
        return

    for s in SYMBOLS:
        name = s["name"]
        raw = fetch(s["yahoo"], TF_INTERVAL, TF_RANGE)
        df = prepare(raw, TF_MIN, now)
        if df is None:
            log(f"{name}: маълумот нарасид")
            continue

        cur = df.iloc[-1]
        key = cur["time"].isoformat()
        last = state["bars"].get(name)
        if last == key:
            continue                                    # ин шамъ аллакай таҳлил шудааст
        last_dt = datetime.fromisoformat(last) if last else None
        current_price = float(raw.iloc[-1]["close"])    # нархи ҳозира (шамъи ҳанӯз кушода)

        # Шамъҳои пӯшидаи нав, ки дар танаффус аз даст рафта буданд
        cutoff = now - timedelta(minutes=SIGNAL_MAX_AGE_MIN)
        first_i = len(df) - (MAX_CATCHUP_BARS if last_dt else 1)
        cands = []
        for i in range(max(first_i, EMA_TREND), len(df)):
            t = df.iloc[i]["time"]
            bar_end = t + timedelta(minutes=TF_MIN)
            if last_dt is not None and t <= last_dt:
                continue
            if bar_end < cutoff:
                continue
            if TRADE_HOURS_UTC and not (TRADE_HOURS_UTC[0] <= bar_end.hour < TRADE_HOURS_UTC[1]):
                continue
            cands.append(i)
        if not cands:
            state["bars"][name] = key
            continue

        htf = prepare(fetch(s["yahoo"], HTF_INTERVAL, HTF_RANGE), HTF_MIN, now)
        if htf is None:
            log(f"{name}: маълумоти H1 нарасид")
            continue

        found = None
        for i in cands:
            bar_end = df.iloc[i]["time"] + timedelta(minutes=TF_MIN)
            htf_part = htf[htf["time"] + timedelta(minutes=HTF_MIN) <= bar_end]
            if len(htf_part) < 2:
                continue
            res = analyze(df.iloc[:i + 1], htf_part)
            if res is not None and res[1] >= MIN_SCORE:
                found = (i, res)                        # охирин сигнал боқӣ мемонад
        if found is None:
            state["bars"][name] = key
            continue

        i, (direction, score, reasons) = found
        row = df.iloc[i]
        age_min = (now - (row["time"] + timedelta(minutes=TF_MIN))).total_seconds() / 60
        text = build_message(s, direction, score, reasons, float(row["close"]), float(row["atr"]),
                             age_min, current_price)
        if text is None:
            log(f"{name}: сигнал дер шуд (нарх аллакай аз SL гузашт), нафиристода шуд")
            state["bars"][name] = key
            continue
        if send_telegram(text):
            log(f"Сигнал фиристода шуд: {name} {direction} хол={score} ({age_min:.0f} дақиқа пеш)")
            state["bars"][name] = key                   # агар фиристода нашуд, дафъаи оянда такрор мекунем

    today = now.strftime("%Y-%m-%d")
    if state.get("heartbeat") != today and now.hour >= 7:
        if send_telegram("💓 Боти крипто/тилло имрӯз кор карда истодааст."):
            state["heartbeat"] = today

    save_state(state)


if __name__ == "__main__":
    main()
    
