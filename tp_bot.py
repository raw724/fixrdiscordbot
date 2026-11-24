from datetime import datetime, timezone
import os
import re
import threading
import time
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from flask import Flask, jsonify
import requests

# --- WEB SERVER ---
app = Flask(__name__)

# --- TICKET BOT CONFIG ---
FIXR_URLS = [
    "https://fixr.co/organiser/timepiece",
    "https://fixr.co/venue/1107",
]
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK")
BASE_POLL_INTERVAL = max(1, int(os.environ.get("POLL_INTERVAL", 5)))
MAX_BACKOFF_SECONDS = 120
BLOCK_ALERT_THRESHOLD = 6
PENDING_MISS_THRESHOLD = 6

# Initialize scraper ONCE outside the loop to prevent memory leaks and maintain session state
scraper = cffi_requests.Session(impersonate="chrome")


def _utc_now_iso():
    """Return the current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _get_webhook_url():
    """Return the configured Discord webhook URL from environment or module default."""
    return os.environ.get("DISCORD_WEBHOOK") or DISCORD_WEBHOOK


def _is_webhook_configured():
    """Return True if a Discord webhook URL is currently configured."""
    return bool(_get_webhook_url())


state_lock = threading.Lock()
bot_state = {
    "started_at": _utc_now_iso(),
    "baseline_established": False,
    "last_check_at": None,
    "last_success_at": None,
    "consecutive_failures": 0,
    "last_error": None,
    "url_status": {},
    "tracked_events": 0,
    "pending_on_sale": 0,
    "webhook_configured": _is_webhook_configured(),
    "block_alert_sent": False,
}


def _update_bot_state(**updates):
    """Thread-safely update fields in bot_state."""
    with state_lock:
        bot_state.update(updates)
        bot_state["webhook_configured"] = _is_webhook_configured()


def get_status_snapshot():
    """Return a thread-safe snapshot of bot_state with derived overall status."""
    with state_lock:
        snapshot = dict(bot_state)
        snapshot["url_status"] = {k: dict(v) for k, v in bot_state["url_status"].items()}
        snapshot["webhook_configured"] = _is_webhook_configured()

    if snapshot["consecutive_failures"] > 0:
        snapshot["status"] = "BLOCKED/ERROR"
    elif snapshot["baseline_established"]:
        snapshot["status"] = "OK"
    else:
        snapshot["status"] = "STARTING"
    return snapshot


@app.route("/")
def home():
    """Return a concise plain-text health summary while keeping HTTP 200 for Render pings."""
    snapshot = get_status_snapshot()
    return (
        f"Fixr Bot Status: {snapshot['status']} | "
        f"Last Success: {snapshot['last_success_at'] or 'never'} | "
        f"Consecutive Failures: {snapshot['consecutive_failures']} | "
        f"Last Error: {snapshot['last_error'] or 'none'} | "
        f"Tracked Events: {snapshot['tracked_events']} | "
        f"Pending On Sale: {snapshot['pending_on_sale']}",
        200,
    )


@app.route("/status")
def status_endpoint():
    """Return detailed JSON health and per-URL monitoring status."""
    return jsonify(get_status_snapshot()), 200


def run_server():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


def normalize_event_url(event_url):
    """Strip query parameters, URL fragments, and trailing slashes from an event URL."""
    return event_url.split("?")[0].split("#")[0].rstrip("/")


def extract_event_id(event_url):
    """Extract the trailing numeric Fixr event ID from an event URL, if present."""
    clean_path = normalize_event_url(event_url)
    match = re.search(r"(\d+)$", clean_path)
    return match.group(1) if match else None


def event_key(event_url):
    """Return a stable identifier for an event URL, preferring its numeric Fixr ID."""
    return extract_event_id(event_url) or normalize_event_url(event_url)


def check_event_ticket_status(event_url):
    """
    Checks the Fixr event API to determine whether tickets are currently available
    to buy ('on_sale'), not yet released ('on_sale_soon'), promo-code locked
    ('promo_only'), or unavailable ('sold_out').
    Returns (status, event_name) where status may also be None on API error.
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
            return "promo_only", event_name
        return "sold_out", event_name

    except Exception as e:
        print(f"Error checking ticket status for {event_url}: {e}", flush=True)
        return None, None


def send_discord_notification(message, event_url="system"):
    """Send a notification message to the configured Discord webhook."""
    webhook = _get_webhook_url()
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


def fetch_url_event_links(url):
    """Fetch a single Fixr organiser/venue page and return (links_set_or_None, status_info)."""
    try:
        response = scraper.get(url, timeout=10)

        if response.status_code != 200:
            print(
                f"Blocked or error (Status {response.status_code}) for {url}. Retrying...",
                flush=True,
            )
            return None, f"HTTP {response.status_code}"

        soup = BeautifulSoup(response.text, "html.parser")
        events = soup.find_all("a", href=True)
        ticket_links = {a["href"] for a in events if "/event/" in a["href"]}

        formatted_links = set()
        for link in ticket_links:
            if link.startswith("http"):
                formatted_links.add(link)
            else:
                formatted_links.add(f"https://fixr.co{link}")

        return formatted_links, "HTTP 200"

    except Exception as e:
        print(f"Connection error for {url}: {e}", flush=True)
        return None, str(e)


def fetch_all_event_links():
    """
    Fetch all configured FIXR_URLS independently so one failing URL never blinds others.
    Returns (union_of_links_or_None_if_all_failed, all_succeeded, error_summary_or_None).
    """
    combined_links = set()
    any_success = False
    all_succeeded = True
    errors = []
    url_statuses = {}
    checked_at = _utc_now_iso()

    for url in FIXR_URLS:
        links, status_info = fetch_url_event_links(url)
        if links is not None:
            any_success = True
            combined_links.update(links)
            url_statuses[url] = {
                "status": status_info,
                "events_found": len(links),
                "updated_at": checked_at,
            }
        else:
            all_succeeded = False
            errors.append(f"{url}: {status_info}")
            url_statuses[url] = {
                "status": status_info,
                "events_found": 0,
                "updated_at": checked_at,
            }

    _update_bot_state(last_check_at=checked_at, url_status=url_statuses)
    error_summary = "; ".join(errors) if errors else None
    return (combined_links if any_success else None), all_succeeded, error_summary


def get_event_links():
    """Return event links across FIXR_URLS, or None if every configured URL failed."""
    links, _, _ = fetch_all_event_links()
    return links


def _calculate_backoff(consecutive_failures):
    """Compute exponential backoff capped at MAX_BACKOFF_SECONDS."""
    if consecutive_failures <= 0:
        return BASE_POLL_INTERVAL
    exponent = min(consecutive_failures - 1, 5)
    return min(BASE_POLL_INTERVAL * (2**exponent), MAX_BACKOFF_SECONDS)


def _record_failure_cycle(runtime, error_summary):
    """Update outage tracking state and send a one-time Discord alert if threshold is reached."""
    runtime["consecutive_failures"] += 1
    _update_bot_state(
        consecutive_failures=runtime["consecutive_failures"],
        last_error=error_summary,
    )

    if (
        runtime["consecutive_failures"] >= BLOCK_ALERT_THRESHOLD
        and not runtime["block_alert_sent"]
        and _is_webhook_configured()
    ):
        msg = (
            f"⚠️ **FIXR BOT BLOCKED / UNABLE TO REACH FIXR** ⚠️\n"
            f"Consecutive failed checks: **{runtime['consecutive_failures']}**\n"
            f"Latest error: `{error_summary}`\n"
            f"You will NOT receive ticket drop notifications until this recovers. "
            f"Backing off retries up to {MAX_BACKOFF_SECONDS}s."
        )
        if send_discord_notification(msg, "bot_health"):
            runtime["block_alert_sent"] = True
            _update_bot_state(block_alert_sent=True)


def _record_success_cycle(runtime, error_summary=None):
    """Reset failure state and send a Discord recovery alert if an outage alert was sent."""
    if runtime["block_alert_sent"]:
        recovery_msg = (
            "✅ **FIXR BOT RECOVERED!** ✅\n"
            "Fixr is reachable again and ticket monitoring has resumed."
        )
        if send_discord_notification(recovery_msg, "bot_health") or not _is_webhook_configured():
            runtime["block_alert_sent"] = False

    runtime["consecutive_failures"] = 0
    _update_bot_state(
        consecutive_failures=0,
        last_success_at=_utc_now_iso(),
        last_error=error_summary,
        block_alert_sent=runtime["block_alert_sent"],
    )


def _build_new_event_message(status, event_name, event_url):
    """Format the Discord alert message for a newly discovered Fixr event."""
    name_line = f"Event: **{event_name}**\n" if event_name else ""
    if status == "on_sale_soon":
        return (
            f"⏳ **NEW EVENT POSTED (ON SALE SOON)** ⏳\n"
            f"{name_line}"
            f"Status: 🕒 **Tickets say 'On Sale Soon' (not available to buy yet).**\n"
            f"🔄 *Monitoring this event and will send another alert the instant tickets go on sale!*\n"
            f"Direct Link: {event_url}"
        )
    if status == "on_sale":
        return (
            f"🚨 **NEW TICKETS LIVE (ON SALE NOW)!** 🚨\n"
            f"{name_line}"
            f"Status: ✅ **Tickets are available to buy right now!**\n"
            f"Direct Link: {event_url}"
        )
    if status == "promo_only":
        return (
            f"🔑 **NEW EVENT LIVE (PROMO CODE REQUIRED)!** 🔑\n"
            f"{name_line}"
            f"Status: 🔒 **Only promo-code tickets are currently open.**\n"
            f"Direct Link: {event_url}"
        )
    return f"🚨 **NEW TICKETS LIVE!** 🚨\n{name_line}Direct Link: {event_url}"


def _process_pending_on_sale(pending_on_sale, current_by_id, all_succeeded):
    """
    Poll events that were 'On Sale Soon' and alert when public tickets go live.
    Avoids discarding events on a single missing scrape cycle.
    """
    for eid, entry in list(pending_on_sale.items()):
        if current_by_id is not None:
            if eid in current_by_id:
                entry["misses"] = 0
                entry["url"] = current_by_id[eid]
            elif all_succeeded:
                entry["misses"] += 1
                if entry["misses"] >= PENDING_MISS_THRESHOLD:
                    print(
                        f"Removing missing event {entry['url']} from 'On Sale Soon' watch after {entry['misses']} missed checks.",
                        flush=True,
                    )
                    pending_on_sale.pop(eid, None)
                    continue

        status, event_name = check_event_ticket_status(entry["url"])
        if status == "on_sale":
            print(f"🚨 TICKETS NOW ON SALE for {event_name or entry['url']}! 🚨", flush=True)
            name_line = f"Event: **{event_name}**\n" if event_name else ""
            msg = (
                f"🚨 **TICKETS NOW ON SALE!** 🚨\n"
                f"{name_line}"
                f"Status: ✅ **Tickets that were 'On Sale Soon' are NOW LIVE to buy!**\n"
                f"Direct Link: {entry['url']}"
            )
            sent = send_discord_notification(msg, entry["url"])
            if sent or not _is_webhook_configured():
                pending_on_sale.pop(eid, None)
        elif status == "sold_out":
            entry["sold_out_count"] += 1
            if entry["sold_out_count"] >= 3:
                pending_on_sale.pop(eid, None)
        elif status is not None:
            entry["sold_out_count"] = 0


def bot_loop():
    """Main 24/7 Fixr monitoring loop with backoff, retries, and health tracking."""
    if not _is_webhook_configured():
        print(
            "WARNING: DISCORD_WEBHOOK environment variable is not set. The bot will not be able to send messages to Discord.",
            flush=True,
        )

    runtime = {
        "consecutive_failures": 0,
        "block_alert_sent": False,
    }
    known_events = {}
    pending_on_sale = {}
    unknown_status = {}

    print("Establishing baseline events...", flush=True)
    while True:
        try:
            baseline_links, _, error_summary = fetch_all_event_links()
            if baseline_links is not None:
                _record_success_cycle(runtime, error_summary)
                for raw_url in baseline_links:
                    clean_url = normalize_event_url(raw_url)
                    eid = event_key(raw_url)
                    known_events[eid] = clean_url

                for eid, clean_url in known_events.items():
                    status, event_name = check_event_ticket_status(clean_url)
                    if status == "on_sale_soon":
                        pending_on_sale[eid] = {"url": clean_url, "misses": 0, "sold_out_count": 0}
                        print(
                            f"Baseline event '{event_name or clean_url}' is currently 'On Sale Soon'. Monitoring for ticket release...",
                            flush=True,
                        )
                    elif status is None:
                        unknown_status[eid] = clean_url

                _update_bot_state(
                    baseline_established=True,
                    tracked_events=len(known_events),
                    pending_on_sale=len(pending_on_sale),
                )
                print(
                    f"Baseline established! Tracking {len(known_events)} events ({len(pending_on_sale)} 'On Sale Soon'). Monitoring for drops...",
                    flush=True,
                )
                break

            _record_failure_cycle(runtime, error_summary or "Failed to fetch Fixr pages")
        except Exception as e:
            print(f"Unexpected error during baseline setup: {e}", flush=True)
            _record_failure_cycle(runtime, str(e))

        time.sleep(_calculate_backoff(runtime["consecutive_failures"]))

    while True:
        sleep_seconds = BASE_POLL_INTERVAL
        try:
            current_links, all_succeeded, error_summary = fetch_all_event_links()

            if current_links is None:
                _record_failure_cycle(runtime, error_summary or "All Fixr URLs failed")
                if runtime["consecutive_failures"] < 3 and pending_on_sale:
                    _process_pending_on_sale(pending_on_sale, None, False)
                    _update_bot_state(pending_on_sale=len(pending_on_sale))
                sleep_seconds = _calculate_backoff(runtime["consecutive_failures"])
            else:
                _record_success_cycle(runtime, error_summary)
                current_by_id = {
                    event_key(raw_url): normalize_event_url(raw_url)
                    for raw_url in current_links
                }

                new_eids = [eid for eid in current_by_id if eid not in known_events]
                if new_eids:
                    print("🚨 NEW TICKETS DROPPED! 🚨", flush=True)
                    for eid in new_eids:
                        url = current_by_id[eid]
                        status, event_name = check_event_ticket_status(url)
                        msg = _build_new_event_message(status, event_name, url)
                        sent = send_discord_notification(msg, url)
                        if sent or not _is_webhook_configured():
                            known_events[eid] = url
                            if status == "on_sale_soon":
                                pending_on_sale[eid] = {"url": url, "misses": 0, "sold_out_count": 0}
                            elif status is None:
                                unknown_status[eid] = url
                else:
                    print("Checked page successfully. No new drops.", flush=True)

                for eid, url in list(unknown_status.items()):
                    status, _ = check_event_ticket_status(url)
                    if status == "on_sale_soon":
                        pending_on_sale[eid] = {"url": url, "misses": 0, "sold_out_count": 0}
                        unknown_status.pop(eid, None)
                    elif status is not None:
                        unknown_status.pop(eid, None)

                _process_pending_on_sale(pending_on_sale, current_by_id, all_succeeded)
                _update_bot_state(
                    tracked_events=len(known_events),
                    pending_on_sale=len(pending_on_sale),
                )
        except Exception as e:
            print(f"Unexpected error in bot_loop: {e}", flush=True)
            _record_failure_cycle(runtime, str(e))
            sleep_seconds = _calculate_backoff(runtime["consecutive_failures"])

        time.sleep(sleep_seconds)


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    run_server()
