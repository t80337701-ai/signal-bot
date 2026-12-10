"""
Боти хабарҳо барои GitHub Actions + Telegram
============================================
1. Тақвими иқтисодӣ: ҳар рӯз субҳ рӯйхати хабарҳои МУҲИМИ имрӯз (CPI, NFP, Fed ва ғ.)
2. Пеш аз ҳар хабари муҳим (тақрибан 30 дақиқа) огоҳӣ мефиристад
3. Сарлавҳаҳои хабарҳои нав аз RSS (крипто, форекс/тилло)

Вақтҳо ба вақти ТОҶИКИСТОН (UTC+5) нишон дода мешаванд.
Бо ҳамон токени Telegram кор мекунад (TG_TOKEN, TG_CHAT_ID дар GitHub Secrets).
Худаш савдо намекунад, танҳо огоҳ мекунад.
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# ===================== ТАНЗИМОТ =====================
TG_TOKEN = re.sub(r"[^0-9A-Za-z:_\-]", "", os.environ.get("TG_TOKEN", ""))
TG_CHAT_ID = re.sub(r"[^0-9\-]", "", os.environ.get("TG_CHAT_ID", ""))
TEST_MODE = os.environ.get("TEST_MODE", "0") == "1"

TJ_OFFSET = timedelta(hours=5)           # вақти Тоҷикистон = UTC+5

# Тақвими иқтисодӣ
CAL_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CURRENCIES = {"USD", "EUR", "GBP"}       # ки барои тилло/крипто/EUR/GBP муҳиманд
IMPACTS = {"High"}                       # "High" = муҳим; "Medium"-ро илова кардан мумкин
ALERT_BEFORE_MIN = 35                    # то 35 дақиқа пеш аз хабар огоҳ мекунад
DAILY_HOUR_TJ = 8                        # рӯйхати имрӯза баъд аз соати 08:00 (Тоҷикистон)
CAL_REFRESH_MIN = 60                     # тақвимро на зиёдтар аз як бор дар як соат мегирад

# Сарлавҳаҳо (RSS)
RSS_ENABLED = True
MAX_RSS_PER_FEED = 3                     # дар як иҷро аз як манбаъ на зиёдтар аз 3 хабар
FEEDS = [
    {"name": "Cointelegraph", "url": "https://cointelegraph.com/rss", "keywords": None},
    {"name": "FXStreet", "url": "https://www.fxstreet.com/rss/news",
     "keywords": ["gold", "xau", "bitcoin", "btc", "ethereum", "eth", "fed", "powell",
                  "cpi", "nfp", "inflation", "dollar", "usd", "rate"]},
]

STATE_FILE = "news_state.json"
# =====================================================


def utcnow():
    return datetime.now(timezone.utc)


def log(msg):
    print(utcnow().strftime("%H:%M:%S"), "|", msg, flush=True)


# ---------- Telegram ----------
def send_telegram(text):
    if not TG_TOKEN or not TG_CHAT_ID:
        log("[Telegram танзим нашудааст] " + text.replace("\n", " | "))
        return False
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": TG_CHAT_ID, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15)
        return True
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except Exception:
            desc = ""
        log(f"Хатогии Telegram: HTTP {e.code} {desc}")
        return False
    except Exception as e:
        log(f"Хатогии Telegram: {type(e).__name__}")
        return False


# ---------- Умумӣ ----------
def http_get(url, timeout=20, retries=2):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(3_000_000)
        except Exception as e:
            code = getattr(e, "code", "")
            log(f"Хатогии боргирӣ ({url.split('/')[2]}): {type(e).__name__} {code}")
            time.sleep(2)
    return None


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("alerted", [])
    st.setdefault("seen", {})
    return st


def save_state(st):
    st["alerted"] = st["alerted"][-200:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, ensure_ascii=False)


def tj_time(dt_utc):
    return (dt_utc + TJ_OFFSET).strftime("%H:%M")


# ---------- Тақвими иқтисодӣ ----------
def parse_calendar(raw):
    """Фақат хабарҳои муҳим ва асъорҳои лозимиро нигоҳ медорад."""
    events = []
    for e in json.loads(raw):
        try:
            if e.get("impact") not in IMPACTS or e.get("country") not in CURRENCIES:
                continue
            t = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
            events.append({
                "id": f"{t.isoformat()}|{e['country']}|{e['title']}",
                "title": e["title"], "cur": e["country"], "time": t.isoformat(),
                "forecast": e.get("forecast") or "-", "previous": e.get("previous") or "-",
            })
        except Exception:
            continue
    events.sort(key=lambda x: x["time"])
    return events


def get_events(state, now):
    cache = state.get("cal")
    if cache:
        age = now - datetime.fromisoformat(cache["fetched"])
        if age < timedelta(minutes=CAL_REFRESH_MIN):
            return cache["events"], True
    raw = http_get(CAL_URL)
    if raw is not None:
        try:
            events = parse_calendar(raw)
            state["cal"] = {"fetched": now.isoformat(), "events": events}
            return events, True
        except Exception as e:
            log(f"Хатогии тақвим: {type(e).__name__}")
    if cache:
        return cache["events"], False        # тақвими кӯҳна, аз ҳеҷ беҳтар
    return None, False


WARN = ("⚠️ Дар вақти хабар спред васеъ мешавад ва нарх якбора ҳаракат мекунад. "
        "Сигнал ва савдоро 15 дақиқа пеш ва пас аз хабар бодиққат гиред.")


def event_line(ev, with_date=False):
    t = datetime.fromisoformat(ev["time"])
    when = (t + TJ_OFFSET).strftime("%d.%m %H:%M") if with_date else tj_time(t)
    return f"{when} | {ev['cur']} | {ev['title']} | Пешбинӣ: {ev['forecast']} | Пештар: {ev['previous']}"


def run_calendar(state, now):
    events, fresh = get_events(state, now)
    if events is None:
        log("Тақвим дастрас нест")
        return

    # 1) Рӯйхати имрӯза (як бор дар як рӯз)
    tj_now = now + TJ_OFFSET
    today = tj_now.strftime("%Y-%m-%d")
    if state.get("daily") != today and tj_now.hour >= DAILY_HOUR_TJ:
        todays = [e for e in events
                  if (datetime.fromisoformat(e["time"]) + TJ_OFFSET).strftime("%Y-%m-%d") == today]
        if todays:
            text = "📅 Хабарҳои муҳими имрӯз (вақти Тоҷикистон):\n\n" + "\n".join(event_line(e) for e in todays) + "\n\n" + WARN
        else:
            text = "📅 Имрӯз хабари муҳими иқтисодӣ нест ✅"
        if send_telegram(text):
            state["daily"] = today

    # 2) Огоҳӣ пеш аз хабар
    for ev in events:
        t = datetime.fromisoformat(ev["time"])
        mins = (t - now).total_seconds() / 60
        if 0 < mins <= ALERT_BEFORE_MIN and ev["id"] not in state["alerted"]:
            text = (f"🔔 Дар ~{int(mins)} дақиқа хабари муҳим!\n"
                    f"{ev['cur']}: {ev['title']}\n"
                    f"Вақт: {tj_time(t)} (Тоҷикистон)\n"
                    f"Пешбинӣ: {ev['forecast']} | Пештар: {ev['previous']}\n\n{WARN}")
            if send_telegram(text):
                state["alerted"].append(ev["id"])


# ---------- Сарлавҳаҳо (RSS) ----------
def parse_rss(raw):
    root = ET.fromstring(raw)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if title and link:
            items.append((title, link))
    return items


def run_rss(state):
    for feed in FEEDS:
        raw = http_get(feed["url"])
        if raw is None:
            continue
        try:
            items = parse_rss(raw)[:15]
        except Exception as e:
            log(f"Хатогии RSS {feed['name']}: {type(e).__name__}")
            continue
        seen = state["seen"].get(feed["name"])
        links = [l for _, l in items]
        if seen is None:                      # бори аввал: фақат сабт, нафиристем (то хабарҳои кӯҳна наоянд)
            state["seen"][feed["name"]] = links
            continue
        new = [(t, l) for t, l in items if l not in seen]
        kws = feed.get("keywords")
        if kws:
            new = [(t, l) for t, l in new if any(k in t.lower() for k in kws)]
        sent = 0
        for title, link in reversed(new):     # аввал кӯҳнатарин
            if sent >= MAX_RSS_PER_FEED:
                break
            if send_telegram(f"📰 {feed['name']}\n{title}\n{link}"):
                sent += 1
        state["seen"][feed["name"]] = list(dict.fromkeys(links + seen))[:100]


# ---------- Санҷиш ----------
def run_test(state, now):
    lines = ["✅ Боти хабарҳо кор мекунад!"]
    events, fresh = get_events(state, now)
    if events is None:
        lines.append("Тақвим: дастрас нест ❌")
    else:
        lines.append(f"Тақвим: {len(events)} хабари муҳими ҳафта ✅")
        upcoming = [e for e in events if datetime.fromisoformat(e["time"]) > now][:3]
        for e in upcoming:
            lines.append("• " + event_line(e, with_date=True))
    if RSS_ENABLED:
        for feed in FEEDS:
            raw = http_get(feed["url"])
            ok = False
            if raw is not None:
                try:
                    ok = len(parse_rss(raw)) > 0
                except Exception:
                    ok = False
            lines.append(f"{feed['name']}: {'✅' if ok else '❌'}")
    send_telegram("\n".join(lines))


def main():
    now = utcnow()
    state = load_state()
    if TEST_MODE:
        run_test(state, now)
        save_state(state)
        return
    run_calendar(state, now)
    if RSS_ENABLED:
        run_rss(state)
    save_state(state)


if __name__ == "__main__":
    main()
      
