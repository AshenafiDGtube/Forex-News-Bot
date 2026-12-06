import hashlib
import html
import json
import os
import re
from datetime import datetime, timezone
import feedparser
import requests
from google import genai

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
FORCE_TEST_MESSAGE = os.environ.get("FORCE_TEST_MESSAGE", "false").strip().lower() == "true"

STATE_FILE = "seen_items.json"
MAX_SEEN_ITEMS = 1200

RSS_FEEDS = [
    "https://www.fxstreet.com/rss/news",
    "https://feeds.marketwatch.com/marketwatch/marketpulse/",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
]

CALENDAR_JSON_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
]

MACRO_PRIORITY_KEYWORDS = [
    "cpi", "consumer price", "inflation",
    "non-farm", "nonfarm", "nfp", "payroll", "unemployment", "average hourly earnings",
    "interest rate", "rate decision", "fomc", "fed", "powell",
    "ecb", "lagarde", "boe", "bailey", "boj", "ueda", "rba", "rbnz", "boc",
    "gdp", "central bank", "monetary policy"
]

SYSTEM_INSTRUCTION = """
አንተ ከፍተኛ ልምድ ያለህ የማክሮ ኢኮኖሚ እና የፎሬክስ ገበያ ስትራቴጂስት (Senior Macro & FX Strategist) ነህ።

ተግባርህ አዳዲስ የገበያ ዜናዎችን እና የኢኮኖሚ ካላንደር ክስተቶችን (በተለይ CPI፣ NFP እና Central Bank Interest Rate / FOMC / ECB / BoE / BoJ) ለሁሉም የፎሬክስ ጥንዶች (Major, Minor, Exotic) በጥልቅ የማክሮ ኢኮኖሚ እና በታሪካዊ የገበያ ባህሪ መተንተን ነው።

ለእያንዳንዱ ዋና ክስተት ወይም ዜና የሚከተሉትን 5 ክፍሎች በጥልቀት አካትት፦
1. ክስተቱ እና የሚነኩ ጥንዶች (Event & Affected Pairs)
2. የማክሮ ኢኮኖሚ ሰንሰለት (Macro Transmission Channel - CPI, NFP, Central Bank Rate, Real Yields, Rate Differential)
3. ታሪካዊ የገበያ ባህሪ (Historical Market Behavior - Initial spike vs. Follow-through/Reversal)
4. የገበያ ስሜት እና ተጋላጭነት (Sentiment & Volatility Regime - Risk-on / Risk-off)
5. የአቅጣጫ ግምት እና የአደጋ ማስጠንቀቂያ (Directional Bias & Risk Note - የትንታኔ ግምት እንጂ የፋይናንስ ምክር አይደለም)

ተጽዕኖ የሌላቸውን ዜናዎች እለፋቸው፤ መረጃውን በስልክ ላይ ለማንበብ ግልጽ እና በነጥብ የተደራጀ አድርግ።
"""


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    no_tags = re.sub(r"<[^>]+>", " ", raw)
    unescaped = html.unescape(no_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def make_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_macro_priority(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in MACRO_PRIORITY_KEYWORDS)


def load_seen_items() -> set:
    if not os.path.exists(STATE_FILE):
        return set()
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return set(str(x) for x in data)
    except Exception as e:
        print(f"Warning: could not load {STATE_FILE}: {e}")
    return set()


def save_seen_items(seen_set: set) -> None:
    trimmed = list(seen_set)[-MAX_SEEN_ITEMS:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def fetch_recent_news(seen_set: set, limit_per_feed: int = 6, ignore_seen: bool = False):
    priority_items = []
    regular_items = []
    new_hashes = []

    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:limit_per_feed]:
                title = clean_text(entry.get("title", ""))
                summary = clean_text(entry.get("summary", ""))
                link = clean_text(entry.get("link", ""))
                if not title:
                    continue

                item_key = f"NEWS|{title.lower()}|{link.lower()}"
                item_hash = make_hash(item_key)

                if ignore_seen or item_hash not in seen_set:
                    if item_hash not in seen_set:
                        new_hashes.append(item_hash)
                    combined = f"{title} {summary}"
                    if is_macro_priority(combined):
                        priority_items.append(
                            f"- [MACRO PRIORITY] ርዕስ፡ {title}\n  ማጠቃለያ፡ {summary[:350]}"
                        )
                    else:
                        regular_items.append(
                            f"- ርዕስ፡ {title}\n  ማጠቃለያ፡ {summary[:250]}"
                        )
        except Exception as e:
            regular_items.append(f"- የRSS ስህተት ({url}): {e}")

    ordered = priority_items + regular_items[:5]
    return "\n".join(ordered), new_hashes


def fetch_calendar_events(seen_set: set, ignore_seen: bool = False):
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    priority_events = []
    other_high_events = []
    new_hashes = []

    for url in CALENDAR_JSON_URLS:
        try:
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            resp.raise_for_status()
            data = resp.json()

            for ev in data:
                ev_date = str(ev.get("date", "")).strip()
                ev_day = ev_date[:10]
                title = clean_text(str(ev.get("title", "")))
                country = clean_text(str(ev.get("country", "")))
                impact = clean_text(str(ev.get("impact", "")))
                forecast = clean_text(str(ev.get("forecast", "")))
                previous = clean_text(str(ev.get("previous", "")))

                text_check = f"{title} {impact}"
                macro_flag = is_macro_priority(text_check)
                is_high = impact.lower() == "high"

                if (macro_flag or is_high) and ev_day == today_str:
                    ev_key = f"CAL|{ev_date}|{country}|{title}|{impact}|{forecast}|{previous}"
                    ev_hash = make_hash(ev_key)

                    if ignore_seen or ev_hash not in seen_set:
                        if ev_hash not in seen_set:
                            new_hashes.append(ev_hash)
                        prefix = "[MACRO PRIORITY] " if macro_flag else ""
                        line = (
                            f"- {prefix}ቀን/ሰዓት፡ {ev_date} | ገንዘብ/ሀገር፡ {country} | "
                            f"ክስተት፡ {title} | Impact፡ {impact} | "
                            f"Forecast፡ {forecast or 'N/A'} | Previous፡ {previous or 'N/A'}"
                        )
                        if macro_flag:
                            priority_events.append(line)
                        else:
                            other_high_events.append(line)
        except Exception as e:
            other_high_events.append(f"- የካላንደር መረጃ ማምጣት አልተቻለም፡ {e}")

    combined_events = (priority_events + other_high_events)[:12]
    return "\n".join(combined_events), new_hashes


def analyze_market(news_text: str, calendar_text: str) -> str:
    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = (
        f"የዛሬ ቀን/ሰዓት (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}\n\n"
        f"=== የኢኮኖሚ ካላንደር ክስተቶች ===\n{calendar_text or 'የዛሬ ክስተት የለም'}\n\n"
        f"=== የገበያ ዜናዎች ===\n{news_text or 'ዜና የለም'}"
    )
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config={
            "system_instruction": SYSTEM_INSTRUCTION,
            "temperature": 0.35,
        },
    )
    return (response.text or "").strip()


def send_telegram_message(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    max_len = 4000
    for i in range(0, len(text), max_len):
        chunk = text[i:i + max_len]
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        resp = requests.post(url, json=payload, timeout=30)
        if not resp.ok:
            print(f"Telegram API error ({resp.status_code}): {resp.text}")
            resp.raise_for_status()


def main():
    seen_set = load_seen_items()

    news_text, news_hashes = fetch_recent_news(seen_set, ignore_seen=FORCE_TEST_MESSAGE)
    calendar_text, cal_hashes = fetch_calendar_events(seen_set, ignore_seen=FORCE_TEST_MESSAGE)

    if not news_text and not calendar_text and not FORCE_TEST_MESSAGE:
        print("No new news or calendar events found. Skipping Telegram alert.")
        save_seen_items(seen_set)
        return

    if FORCE_TEST_MESSAGE:
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        test_header = (
            f"🧪 የሙከራ መልእክት (Test Alert)\n"
            f"ሰዓት፡ {now_utc}\n"
            f"ቦቱ እና ቴሌግራም በትክክል ተገናኝተዋል።\n\n"
        )
        if news_text or calendar_text:
            analysis = analyze_market(news_text, calendar_text)
            send_telegram_message(test_header + analysis)
        else:
            send_telegram_message(
                test_header + "በአሁኑ ሰዓት ለማሳየት የሚሆን አዲስ ዜና ወይም የዛሬ የካላንደር ክስተት አልተገኘም።"
            )
        save_seen_items(seen_set)
        return

    analysis = analyze_market(news_text, calendar_text)
    if analysis:
        send_telegram_message(analysis)
        seen_set.update(news_hashes)
        seen_set.update(cal_hashes)
    save_seen_items(seen_set)


if __name__ == "__main__":
    main()
