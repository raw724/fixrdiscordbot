from datetime import datetime, timezone
import json
import os
import random
import re
import threading
import time
from urllib.parse import quote, unquote, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from flask import Flask, jsonify
import requests

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# --- WEB SERVER ---
app = Flask(__name__)


# --- CONFIG HELPERS ---
def _env_int(name, default=None):
    """Read an integer environment variable, returning default if unset or invalid."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        print(f"WARNING: {name}={raw!r} is not an integer; using {default}", flush=True)
        return default


# --- TICKET BOT CONFIG ---
FIXR_URLS = [
    "https://fixr.co/organiser/timepiece",
    "https://fixr.co/venue/1107",
]

DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK")


def build_proxy_url(raw):
    """
    Turn a Byteful proxy string into a URL that curl_cffi can use.

    Accepts either:
      - Byteful's "standard" export:  ip:port:username:password
      - a full URL:                   http://username:password@ip:port

    Credentials are percent-encoded, so passwords containing characters such as
    '@', ':' or '/' don't break the URL. Returns None if raw is empty.
    """
    raw = (raw or "").strip()
    if not raw:
        return None

    if "://" in raw:
        parts = urlsplit(raw)
        if not parts.hostname or not parts.port:
            raise ValueError("PROXY_URL must include a host and port")
        if parts.username is None:
            return raw
        # urlsplit leaves credentials as typed, so re-encode them to be safe.
        # unquote first so an already-encoded password isn't encoded twice.
        user = quote(unquote(parts.username), safe="")
        password = quote(unquote(parts.password or ""), safe="")
        return f"{parts.scheme}://{user}:{password}@{parts.hostname}:{parts.port}"

    pieces = raw.split(":", 3)  # the password may itself contain ':'
    if len(pieces) != 4:
        raise ValueError("PROXY_URL must be ip:port:username:password or a full URL")
    host, port, user, password = pieces
    if not port.isdigit():
        raise ValueError("PROXY_URL port must be a number (expected ip:port:username:password)")
    return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"


try:
    PROXY_URL = build_proxy_url(os.environ.get("PROXY_URL"))
except ValueError as e:
    # Fail loudly instead of silently scraping without the proxy (which would just get blocked).
    raise SystemExit(f"Invalid PROXY_URL: {e}")

BASE_POLL_INTERVAL = max(1, _env_int("POLL_INTERVAL", 30))
REQUEST_TIMEOUT = max(5, _env_int("REQUEST_TIMEOUT", 30))
MAX_BACKOFF_SECONDS = 120
PENDING_MISS_THRESHOLD = 6
FAILURE_ALERT_THRESHOLD = max(1, _env_int("FAILURE_ALERT_THRESHOLD", 10))

# Optional active window in UK time, e.g. ACTIVE_START_HOUR=9, ACTIVE_END_HOUR=21.
# Leave both unset to poll 24/7.
ACTIVE_START_HOUR = _env_int("ACTIVE_START_HOUR")
ACTIVE_END_HOUR = _env_int("ACTIVE_END_HOUR")

# Optional path for persisting tracked events across restarts (needs a persistent disk).
STATE_FILE = os.environ.get("STATE_FILE")

CLOUDFLARE_MARKERS = ("<title>just a moment", "cf-browser-verification", "cf-chl-opt")


def _build_scraper():
    """Create the shared HTTP session, routed through PROXY_URL when configured."""
    kwargs = {"impersonate": "chrome"}
    if PROXY_URL:
        kwargs["proxies"] = {"http": PROXY_URL, "https": PROXY_URL}
    return cffi_requests.Session(**kwargs)


# Initialize scraper ONCE outside the loop to maintain session state
scraper = _build_scraper()


def _redact(text):
    """Strip proxy credentials from text before it reaches logs, /status or Discord."""
    if not text or not PROXY_URL:
        return text
    userinfo = urlsplit(PROXY_URL).netloc.rpartition("@")[0]
    for secret in (PROXY_URL, userinfo, os.environ.get("PROXY_URL", "")):
        if secret:
            text = text.replace(secret, "***")
    return text


def log_proxy_egress_ip():
    """Log the public IP seen through the proxy, so you can confirm it's the static UK IP."""
    if not PROXY_URL:
        return
    try:
        response = scraper.get("https://api.ipify.org", timeout=REQUEST_TIMEOUT)
        print(f"Proxy check: requests leave from {response.text.strip()} (HTTP {response.status_code})", flush=True)
    except Exception as e:
        print(f"Proxy check failed: {_redact(str(e))}", flush=True)


def _utc_now_iso():
    """Return the current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _get_webhook_url():
    """Return the configured Discord webhook URL from environment or module default."""
    return os.environ.get("DISCORD_WEBHOOK") or DISCORD_WEBHOOK


def _is_webhook_configured():
    """Return True if a Discord webhook URL is currently configured."""
    return bool(_get_webhook_url())


def in_active_hours():
    """Return True if polling is allowed right now (always True if no window is set)."""
    if ACTIVE_START_HOUR is None or ACTIVE_END_HOUR is None:
        return True
    try:
        now = datetime.now(ZoneInfo("Europe/London")) if ZoneInfo else datetime.now(timezone.utc)
    except Exception:
        now = datetime.now(timezone.utc)
    hour = now.hour
    if ACTIVE_START_HOUR <= ACTIVE_END_HOUR:
        return ACTIVE_START_HOUR <= hour < ACTIVE_END_HOUR
    return hour >= ACTIVE_START_HOUR or hour < ACTIVE_END_HOUR


state_lock = threading.Lock()

bot_state = {
    "started_at": _utc_now_iso(),
    "baseline_established": False,
    "last_check_at": None,
    "last_success_at": None,
    "last_notification_at": None,
    "consecutive_failures": 0,
    "last_error": None,
    "url_status": {},
    "tracked_events": 0,
    "pending_on_sale": 0,
    "webhook_configured": _is_webhook_configured(),
    "webhook_invalid": False,
    "proxy_configured": bool(PROXY_URL),
    "active_hours": (
        f"{ACTIVE_START_HOUR}-{ACTIVE_END_HOUR} UK"
        if ACTIVE_START_HOUR is not None and ACTIVE_END_HOUR is not None
        else "24/7"
    ),
}


def _update_bot_state(**updates):
    """Thread-safely update fields in bot_state."""
    with state_lock:
        bot_state.update(updates)
        bot_state["webhook_configured"] = _is_webhook_configured()


def _is_webhook_invalid():
    """Return True if Discord has rejected the webhook URL as invalid/deleted."""
    with state_lock:
        return bool(bot_state.get("webhook_invalid"))


def get_status_snapshot():
    """Return a thread-safe snapshot of bot_state with derived overall status."""
    with state_lock:
        snapshot = dict(bot_state)
        snapshot["url_status"] = {k: dict(v) for k, v in bot_state["url_status"].items()}
    snapshot["webhook_configured"] = _is_webhook_configured()
    snapshot["in_active_hours"] = in_active_hours()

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


# --- STATE PERSISTENCE (optional) ---
_last_saved_state = None


def load_state():
    """Load (known_events, pending_on_sale) from STATE_FILE, or (None, None) if unavailable."""
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return None, None
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        known = dict(data.get("known_events", {}))
        pending = dict(data.get("pending_on_sale", {}))
        for entry in pending.values():
            entry.setdefault("misses", 0)
            entry.setdefault("sold_out_count", 0)
        return known, pending
    except Exception as e:
        print(f"WARNING: Could not load state file {STATE_FILE}: {e}", flush=True)
        return None, None


def save_state_if_changed(known_events, pending_on_sale):
    """Write tracked events to STATE_FILE when they have changed."""
    global _last_saved_state
    if not STATE_FILE:
        return
    payload = json.dumps(
        {"known_events": known_events, "pending_on_sale": pending_on_sale},
        sort_keys=True,
    )
    if payload == _last_saved_state:
        return
    try:
        tmp_path = f"{STATE_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_path, STATE_FILE)
        _last_saved_state = payload
    except Exception as e:
        print(f"WARNING: Could not save state file {STATE_FILE}: {e}", flush=True)


# --- EVENT HELPERS ---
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
            timeout=REQUEST_TIMEOUT,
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
        print(f"Error checking ticket status for {event_url}: {_redact(str(e))}", flush=True)
        return None, None


def send_discord_notification(message, event_url="system"):
    """
    Send a notification message to the configured Discord webhook.

    Handles one rate-limit (429) retry, and flags the webhook as invalid on 401/403/404
    so the bot stops retrying the same message forever.
    """
    webhook = _get_webhook_url()
    if not webhook:
        print(
            "WARNING: Webhook URL is not set. Cannot send Discord message.",
            flush=True,
        )
        return False

    for attempt in range(2):
        try:
            response = requests.post(webhook, json={"content": message}, timeout=10)
        except Exception as e:
            print(
                f"ERROR: Exception occurred while sending Discord message: {e}",
                flush=True,
            )
            return False

        if response.status_code in (200, 204):
            _update_bot_state(webhook_invalid=False, last_notification_at=_utc_now_iso())
            print(f"Successfully sent Discord message for {event_url}", flush=True)
            return True

        if response.status_code == 429 and attempt == 0:
            try:
                retry_after = float(response.json().get("retry_after", 1))
            except Exception:
                retry_after = 1.0
            print(f"Discord rate limited us; retrying in {retry_after}s", flush=True)
            time.sleep(min(max(retry_after, 0.5), 10))
            continue

        if response.status_code in (401, 403, 404):
            print(
                f"ERROR: Discord rejected the webhook (Status {response.status_code}). "
                f"The webhook URL is invalid or was deleted - create a new one and update DISCORD_WEBHOOK.",
                flush=True,
            )
            _update_bot_state(webhook_invalid=True)
            return False

        print(
            f"ERROR: Failed to send Discord message. Status Code: {response.status_code}. Response: {response.text}",
            flush=True,
        )
        return False

    return False


def _should_mark_known(sent):
    """
    Decide whether to record an event as handled after a notification attempt.
    A rejected/missing webhook will never succeed, so don't retry forever.
    """
    return sent or not _is_webhook_configured() or _is_webhook_invalid()


# Number of events last seen per URL, used to detect "200 but suddenly empty" pages.
_last_event_counts = {}


def fetch_url_event_links(url):
    """Fetch a single Fixr organiser/venue page and return (links_set_or_None, status_info)."""
    try:
        response = scraper.get(url, timeout=REQUEST_TIMEOUT)
        if response.status_code == 407:
            print("Proxy rejected our credentials (HTTP 407). Check PROXY_URL.", flush=True)
            return None, "HTTP 407 (proxy auth failed - check PROXY_URL)"
        if response.status_code != 200:
            print(
                f"Blocked or error (Status {response.status_code}) for {url}. Retrying...",
                flush=True,
            )
            return None, f"HTTP {response.status_code}"

        head = response.text[:5000].lower()
        if any(marker in head for marker in CLOUDFLARE_MARKERS):
            print(f"Cloudflare challenge page returned for {url}", flush=True)
            return None, "Cloudflare challenge page"

        soup = BeautifulSoup(response.text, "html.parser")
        events = soup.find_all("a", href=True)
        ticket_links = {a["href"] for a in events if "/event/" in a["href"]}

        formatted_links = set()
        for link in ticket_links:
            if link.startswith("http"):
                formatted_links.add(link)
            else:
                formatted_links.add(f"https://fixr.co{link}")

        # A page that previously listed events and is suddenly empty is far more likely
        # to be blocked or re-laid-out than genuinely empty.
        if not formatted_links and _last_event_counts.get(url, 0) > 0:
            print(f"HTTP 200 but no event links for {url} (blocked or layout changed?)", flush=True)
            return None, "HTTP 200 but no event links (blocked or layout changed)"

        _last_event_counts[url] = len(formatted_links)
        return formatted_links, "HTTP 200"

    except Exception as e:
        err = _redact(str(e))
        print(f"Connection error for {url}: {err}", flush=True)
        return None, err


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
    """Update outage tracking state and send a one-time Discord alert after sustained failure."""
    runtime["consecutive_failures"] += 1
    _update_bot_state(
        consecutive_failures=runtime["consecutive_failures"],
        last_error=error_summary,
    )

    if (
        runtime["consecutive_failures"] >= FAILURE_ALERT_THRESHOLD
        and not runtime.get("down_alerted")
        and _is_webhook_configured()
        and not _is_webhook_invalid()
    ):
        sent = send_discord_notification(
            f"⚠️ **Fixr bot can't reach Fixr** ⚠️\n"
            f"{runtime['consecutive_failures']} failed checks in a row.\n"
            f"Last error: {error_summary or 'unknown'}\n"
            f"You won't get ticket alerts until this recovers.",
            "system",
        )
        if sent:
            runtime["down_alerted"] = True


def _record_success_cycle(runtime, error_summary=None):
    """Reset failure state after a successful scrape cycle (and announce recovery if needed)."""
    runtime["consecutive_failures"] = 0
    _update_bot_state(
        consecutive_failures=0,
        last_success_at=_utc_now_iso(),
        last_error=error_summary,
    )

    if runtime.get("down_alerted"):
        send_discord_notification(
            "✅ **Fixr bot is back online** and checking for tickets again.",
            "system",
        )
        runtime["down_alerted"] = False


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
            if _should_mark_known(sent):
                pending_on_sale.pop(eid, None)
        elif status == "sold_out":
            entry["sold_out_count"] += 1
            if entry["sold_out_count"] >= 3:
                pending_on_sale.pop(eid, None)
        elif status is not None:
            entry["sold_out_count"] = 0


def _establish_baseline(runtime, known_events, pending_on_sale, unknown_status):
    """Fetch current events and record them as known without alerting."""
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
            _record_failure_cycle(runtime, _redact(str(e)))

        time.sleep(_calculate_backoff(runtime["consecutive_failures"]))


def bot_loop():
    """Main 24/7 Fixr monitoring loop with backoff, retries, and health tracking."""
    if not _is_webhook_configured():
        print(
            "WARNING: DISCORD_WEBHOOK environment variable is not set. The bot will not be able to send messages to Discord.",
            flush=True,
        )
    if PROXY_URL:
        print("Using configured proxy for Fixr requests.", flush=True)
        log_proxy_egress_ip()

    runtime = {
        "consecutive_failures": 0,
        "down_alerted": False,
    }

    known_events = {}
    pending_on_sale = {}
    unknown_status = {}

    loaded_known, loaded_pending = load_state()
    if loaded_known is not None:
        # Resume from saved state so anything that dropped while we were offline still alerts.
        known_events.update(loaded_known)
        pending_on_sale.update(loaded_pending)
        _update_bot_state(
            baseline_established=True,
            tracked_events=len(known_events),
            pending_on_sale=len(pending_on_sale),
        )
        print(
            f"Loaded saved state: {len(known_events)} events ({len(pending_on_sale)} 'On Sale Soon').",
            flush=True,
        )
    else:
        _establish_baseline(runtime, known_events, pending_on_sale, unknown_status)
        save_state_if_changed(known_events, pending_on_sale)

    while True:
        if not in_active_hours():
            time.sleep(60)
            continue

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

                        if _should_mark_known(sent):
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
                save_state_if_changed(known_events, pending_on_sale)

        except Exception as e:
            print(f"Unexpected error in bot_loop: {e}", flush=True)
            _record_failure_cycle(runtime, _redact(str(e)))
            sleep_seconds = _calculate_backoff(runtime["consecutive_failures"])

        # Small random jitter so requests don't land on a perfectly regular beat.
        time.sleep(sleep_seconds + random.uniform(0, sleep_seconds * 0.3))


if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    run_server()
