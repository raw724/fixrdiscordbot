import re
import requests
import time
import threading
import os
from bs4 import BeautifulSoup
from flask import Flask
from curl_cffi import requests as cffi_requests

# --- WEB SERVER ---
app = Flask(__name__)


@app.route("/")
def home():
    return "Beast Bot is running!"


def run_server():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


# --- TICKET BOT ---
FIXR_URLS = [
    "https://fixr.co/organiser/timepiece",
    "https://fixr.co/venue/1107",
]
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK")

# Initialize scraper ONCE outside the loop to prevent memory leaks and maintain session state
scraper = cffi_requests.Session(impersonate="chrome")


def extract_event_id(event_url):
    clean_path = event_url.split("?")[0].split("#")[0].rstrip("/")
    match = re.search(r"(\d+)$", clean_path)
    return match.group(1) if match else None


def check_event_ticket_status(event_url):
    """
    Checks the Fixr event API to determine whether tickets are currently available
    to buy ('on_sale'), not yet released ('on_sale_soon'), or unavailable ('sold_out').
    Returns (status, event_name) where status is 'on_sale', 'on_sale_soon', 'sold_out', or None on error.
    """
    event_id = extract_event_id(event_url)
    if not event_id:
        return None, None

    api_url = f"https://api.fixr.co/api/v2/app/event/{event_id}"
    try:
        response = scraper.get(
            api_url,
            headers={"Accept": "application/json", "FIXR-Platform": "web"},
            timeout=10,
        )
        if response.status_code != 200:
            print(
                f"Failed to check ticket status (Status {response.status_code}) for {api_url}",
                flush=True,
            )
            return None, None

        data = response.json()
        event_name = data.get("name") or ""
        tickets = data.get("tickets")
        if not isinstance(tickets, list):
            return None, event_name

        buyable_public = [
            t
            for t in tickets
            if not t.get("sold_out")
            and not t.get("not_yet_valid")
            and not t.get("expired")
            and not t.get("promo_code_required")
        ]
        buyable_any = [
            t
            for t in tickets
            if not t.get("sold_out")
            and not t.get("not_yet_valid")
            and not t.get("expired")
        ]
        on_sale_soon = [
            t
            for t in tickets
            if t.get("not_yet_valid") and not t.get("expired")
        ]

        if buyable_public:
            return "on_sale", event_name
        if on_sale_soon or (len(tickets) == 0 and not data.get("sold_out")):
            return "on_sale_soon", event_name
        if buyable_any:
            return "on_sale", event_name
        return "sold_out", event_name

    except Exception as e:
        print(f"Error checking ticket status for {event_url}: {e}", flush=True)
        return None, None


def send_discord_notification(message, event_url):
    webhook = os.environ.get("DISCORD_WEBHOOK") or DISCORD_WEBHOOK
    if not webhook:
        print(
            "WARNING: Webhook URL is not set. Cannot send Discord message.",
            flush=True,
        )
        return False

    try:
        response = requests.post(webhook, json={"content": message}, timeout=10)
        if response.status_code not in [200, 204]:
            print(
                f"ERROR: Failed to send Discord message. Status Code: {response.status_code}. Response: {response.text}",
                flush=True,
            )
            return False
        print(f"Successfully sent Discord message for {event_url}", flush=True)
        return True
    except Exception as e:
        print(
            f"ERROR: Exception occurred while sending Discord message: {e}",
            flush=True,
        )
        return False


def get_event_links():
    formatted_links = set()
    for url in FIXR_URLS:
        try:
            response = scraper.get(url, timeout=10)

            if response.status_code != 200:
                print(
                    f"Blocked or error (Status {response.status_code}) for {url}. Retrying...",
                    flush=True,
                )
                return None

            soup = BeautifulSoup(response.text, "html.parser")
            events = soup.find_all("a", href=True)

            ticket_links = {a["href"] for a in events if "/event/" in a["href"]}

            for link in ticket_links:
                if link.startswith("http"):
                    formatted_links.add(link)
                else:
                    formatted_links.add(f"https://fixr.co{link}")

        except Exception as e:
            print(f"Connection error for {url}: {e}", flush=True)
            return None

    return formatted_links


def bot_loop():
    if not DISCORD_WEBHOOK:
        print(
            "WARNING: DISCORD_WEBHOOK environment variable is not set. The bot will not be able to send messages to Discord.",
            flush=True,
        )

    print("Establishing baseline events...", flush=True)
    previous_events = None

    while previous_events is None:
        previous_events = get_event_links()
        if previous_events is None:
            time.sleep(5)

    pending_on_sale_events = set()
    unknown_status_events = set()

    for event in previous_events:
        status, event_name = check_event_ticket_status(event)
        if status == "on_sale_soon":
            pending_on_sale_events.add(event)
            print(
                f"Baseline event '{event_name or event}' is currently 'On Sale Soon'. Monitoring for ticket release...",
                flush=True,
            )

    print(
        f"Baseline established! Tracking {len(previous_events)} events ({len(pending_on_sale_events)} 'On Sale Soon'). Monitoring for drops...",
        flush=True,
    )

    while True:
        current_events = get_event_links()

        if current_events is not None:
            new_events = current_events - previous_events

            if new_events:
                print("🚨 NEW TICKETS DROPPED! 🚨", flush=True)
                for event in new_events:
                    status, event_name = check_event_ticket_status(event)
                    name_line = f"Event: **{event_name}**\n" if event_name else ""

                    if status == "on_sale_soon":
                        msg = (
                            f"⏳ **NEW EVENT POSTED (ON SALE SOON)** ⏳\n"
                            f"{name_line}"
                            f"Status: 🕒 **Tickets say 'On Sale Soon' (not available to buy yet).**\n"
                            f"🔄 *Monitoring this event and will send another alert the instant tickets go on sale!*\n"
                            f"Direct Link: {event}"
                        )
                        send_discord_notification(msg, event)
                        pending_on_sale_events.add(event)
                    elif status == "on_sale":
                        msg = (
                            f"🚨 **NEW TICKETS LIVE (ON SALE NOW)!** 🚨\n"
                            f"{name_line}"
                            f"Status: ✅ **Tickets are available to buy right now!**\n"
                            f"Direct Link: {event}"
                        )
                        send_discord_notification(msg, event)
                    else:
                        msg = f"🚨 **NEW TICKETS LIVE!** 🚨\n{name_line}Direct Link: {event}"
                        send_discord_notification(msg, event)
                        if status is None:
                            unknown_status_events.add(event)

                previous_events = current_events
            else:
                print("Checked page successfully. No new drops.", flush=True)

            # Retry status checks for any new events whose initial API check had a temporary error
            for event in list(unknown_status_events):
                if event not in current_events:
                    unknown_status_events.discard(event)
                    continue
                status, _ = check_event_ticket_status(event)
                if status == "on_sale_soon":
                    pending_on_sale_events.add(event)
                    unknown_status_events.discard(event)
                elif status is not None:
                    unknown_status_events.discard(event)

            # Check all 'On Sale Soon' events to see if tickets are now available to buy
            for event in list(pending_on_sale_events):
                if event not in current_events:
                    pending_on_sale_events.discard(event)
                    continue

                status, event_name = check_event_ticket_status(event)
                if status == "on_sale":
                    print(f"🚨 TICKETS NOW ON SALE for {event_name or event}! 🚨", flush=True)
                    name_line = f"Event: **{event_name}**\n" if event_name else ""
                    msg = (
                        f"🚨 **TICKETS NOW ON SALE!** 🚨\n"
                        f"{name_line}"
                        f"Status: ✅ **Tickets that were 'On Sale Soon' are NOW LIVE to buy!**\n"
                        f"Direct Link: {event}"
                    )
                    sent = send_discord_notification(msg, event)
                    webhook_configured = bool(os.environ.get("DISCORD_WEBHOOK") or DISCORD_WEBHOOK)
                    if sent or not webhook_configured:
                        pending_on_sale_events.discard(event)

        time.sleep(5)


if __name__ == "__main__":
    from skiddle_egb_bot import skiddle_bot_loop

    threading.Thread(target=bot_loop, daemon=True).start()
    threading.Thread(target=skiddle_bot_loop, daemon=True).start()
    run_server()
