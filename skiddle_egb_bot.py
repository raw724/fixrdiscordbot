import json
import os
import re
import time
import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

SKIDDLE_URLS = [
    "https://www.skiddle.com/g/the-egb/",
    "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/",
]

UNAVAILABLE_STATUSES = {
    "waiting list",
    "sold out",
    "no tickets available",
    "off sale",
    "unavailable",
    "cancelled",
    "event passed",
    "",
}

NEXT_DATA_RE = re.compile(
    r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)

# Separate session so it never interferes with the Fixr scraper session
skiddle_scraper = cffi_requests.Session(impersonate="chrome")


def extract_next_data(html):
    match = NEXT_DATA_RE.search(html)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except Exception:
        return None


def parse_skiddle_egb_signals(url, html):
    """
    Parses a Skiddle HTML page and returns a set of actionable EGB drop links/states.
    """
    found = set()
    soup = BeautifulSoup(html, "html.parser")

    # 1. Extract any direct Enchanted Garden Ball event links on the page
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        lower_href = href.lower()
        if "/whats-on/" in lower_href and (
            "enchanted-garden-ball" in lower_href
            or ("shobrooke-park" in lower_href and "enchanted" in lower_href)
        ):
            full_link = href if href.startswith("http") else f"https://www.skiddle.com{href}"
            found.add(full_link.rstrip("/"))

    # 2. Inspect Skiddle's embedded __NEXT_DATA__ JSON for brand upcoming count, venue eventsData, or live ticket status
    next_data = extract_next_data(html)
    if next_data:
        page_props = next_data.get("props", {}).get("pageProps", {})

        # Check brand page upcomingEvents counter
        brand = page_props.get("brand", {})
        if brand:
            upcoming = brand.get("meta", {}).get("upcomingEvents", 0) or brand.get("eventsCount", 0)
            if isinstance(upcoming, int) and upcoming > 0:
                found.add(f"https://www.skiddle.com/g/the-egb/#upcoming-{upcoming}")

        # Check venue page eventsData list
        events_data = page_props.get("eventsData")
        if isinstance(events_data, list):
            for ev in events_data:
                if isinstance(ev, dict):
                    ev_name = str(ev.get("eventName") or ev.get("name") or "").lower()
                    ev_link = str(ev.get("link") or ev.get("url") or "").strip()
                    if "enchanted" in ev_name or "egb" in ev_name or "enchanted" in ev_link.lower():
                        if ev_link:
                            full_ev_link = ev_link if ev_link.startswith("http") else f"https://www.skiddle.com{ev_link}"
                            found.add(full_ev_link.rstrip("/"))
                        else:
                            found.add("https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/#egb-event")

        # Check specific event page ticketStatusText (e.g. Waiting List -> Buy Tickets / On Sale)
        event = page_props.get("event", {})
        if event:
            status_text = str(event.get("ticketStatusText", "")).strip()
            tickets_flag = event.get("tickets", 0)
            event_link = (event.get("link") or url).rstrip("/")
            if status_text.lower() not in UNAVAILABLE_STATUSES and tickets_flag:
                found.add(f"{event_link}#status-{status_text.lower().replace(' ', '-')}")

    return found


def get_skiddle_egb_events():
    detected = set()
    for url in SKIDDLE_URLS:
        try:
            response = skiddle_scraper.get(url, timeout=10)
            if response.status_code != 200:
                print(
                    f"[Skiddle EGB] Blocked or error (Status {response.status_code}) for {url}. Retrying...",
                    flush=True,
                )
                return None
            detected.update(parse_skiddle_egb_signals(url, response.text))
        except Exception as e:
            print(f"[Skiddle EGB] Connection error for {url}: {e}", flush=True)
            return None
    return detected


def skiddle_bot_loop():
    discord_webhook = os.environ.get("DISCORD_WEBHOOK")
    if not discord_webhook:
        print(
            "[Skiddle EGB] WARNING: DISCORD_WEBHOOK environment variable is not set.",
            flush=True,
        )

    print("[Skiddle EGB] Establishing baseline Skiddle EGB state...", flush=True)
    previous_signals = None

    while previous_signals is None:
        previous_signals = get_skiddle_egb_events()
        if previous_signals is None:
            time.sleep(10)

    print(
        f"[Skiddle EGB] Baseline established! Tracking {len(previous_signals)} EGB signals on Skiddle. Monitoring for drops...",
        flush=True,
    )

    while True:
        current_signals = get_skiddle_egb_events()

        if current_signals is not None:
            new_signals = current_signals - previous_signals

            if new_signals:
                print("🚨 [Skiddle EGB] NEW EGB TICKETS / EVENT DROPPED ON SKIDDLE! 🚨", flush=True)
                for signal in new_signals:
                    clean_url = signal.split("#")[0]
                    data = {
                        "content": (
                            f"🚨 **ENCHANTED GARDEN BALL (EGB) LIVE ON SKIDDLE!** 🚨\n"
                            f"Direct Link: {clean_url}"
                        )
                    }
                    webhook = os.environ.get("DISCORD_WEBHOOK") or discord_webhook
                    if webhook:
                        try:
                            response = requests.post(webhook, json=data)
                            if response.status_code not in [200, 204]:
                                print(
                                    f"[Skiddle EGB] ERROR: Failed to send Discord message. Status Code: {response.status_code}. Response: {response.text}",
                                    flush=True,
                                )
                            else:
                                print(
                                    f"[Skiddle EGB] Successfully sent Discord message for {clean_url}",
                                    flush=True,
                                )
                        except Exception as e:
                            print(
                                f"[Skiddle EGB] ERROR: Exception occurred while sending Discord message: {e}",
                                flush=True,
                            )
                    else:
                        print(
                            "[Skiddle EGB] WARNING: Webhook URL is not set. Cannot send Discord message.",
                            flush=True,
                        )

                previous_signals = current_signals
            else:
                print("[Skiddle EGB] Checked Skiddle successfully. No new EGB drops.", flush=True)

        time.sleep(10)
