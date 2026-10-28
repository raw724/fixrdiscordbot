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

    print(
        f"Baseline established! Tracking {len(previous_events)} events. Monitoring for drops...",
        flush=True,
    )

    while True:
        current_events = get_event_links()

        if current_events is not None:
            new_events = current_events - previous_events

            if new_events:
                print("🚨 NEW TICKETS DROPPED! 🚨", flush=True)
                for event in new_events:
                    data = {"content": f"🚨 **NEW TICKETS LIVE!** 🚨\nDirect Link: {event}"}
                    if DISCORD_WEBHOOK:
                        try:
                            response = requests.post(DISCORD_WEBHOOK, json=data)
                            if response.status_code not in [200, 204]:
                                print(
                                    f"ERROR: Failed to send Discord message. Status Code: {response.status_code}. Response: {response.text}",
                                    flush=True,
                                )
                            else:
                                print(
                                    f"Successfully sent Discord message for {event}",
                                    flush=True,
                                )
                        except Exception as e:
                            print(
                                f"ERROR: Exception occurred while sending Discord message: {e}",
                                flush=True,
                            )
                    else:
                        print(
                            "WARNING: Webhook URL is not set. Cannot send Discord message.",
                            flush=True,
                        )

                previous_events = current_events
            else:
                print("Checked page successfully. No new drops.", flush=True)

        time.sleep(5)


if __name__ == "__main__":
    from skiddle_egb_bot import skiddle_bot_loop

    threading.Thread(target=bot_loop, daemon=True).start()
    threading.Thread(target=skiddle_bot_loop, daemon=True).start()
    run_server()

