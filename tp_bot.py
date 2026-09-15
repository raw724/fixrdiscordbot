

import requests
import time
import threading
from bs4 import BeautifulSoup
from flask import Flask
import cloudscraper

app = Flask(__name__)
@app.route('/')
def home():
    return "Beast Bot is running!"

def run_server():
    app.run(host="0.0.0.0", port=8080)

FIXR_URL = "https://fixr.co/organiser/timepiece"
DISCORD_WEBHOOK = "https://discordapp.com/api/webhooks/1549388340279775273/nUFqUUDKM19Oh1FDSkXGbOuSAg6syb9MYx4rKs5totlwh6ObA8FkgprN3rm8f1DFfVjQ"


def get_event_links():
    # Bypasses Cloudflare bot protection by mimicking Chrome
    scraper = cloudscraper.create_scraper(browser={
        'browser': 'chrome',
        'platform': 'windows',
        'desktop': True
    })
    
    try:
        response = scraper.get(FIXR_URL, timeout=10)
        
        # If Cloudflare blocks us, don't return 0 events. Return None so we retry.
        if response.status_code != 200:
            print(f"Blocked by Cloudflare (Status {response.status_code}). Retrying...", flush=True)
            return None
            
        soup = BeautifulSoup(response.text, 'html.parser')
        events = soup.find_all('a', href=True)
        
        # Grab exact URLs, ignore everything else on the page
        ticket_links = {a['href'] for a in events if '/event/' in a['href']}
        
        # Format them consistently so the bot can ping you the direct checkout link
        formatted_links = set()
        for link in ticket_links:
            if link.startswith('http'):
                formatted_links.add(link)
            else:
                formatted_links.add(f"https://fixr.co{link}")
                
        return formatted_links
        
    except Exception as e:
        print(f"Connection error: {e}", flush=True)
        return None

def bot_loop():
    print("Establishing baseline events...", flush=True)
    previous_events = None
    
    # Keep trying until we successfully bypass Cloudflare and get a baseline
    while previous_events is None:
        previous_events = get_event_links()
        if previous_events is None:
            time.sleep(5)
            
    print(f"Baseline established! Tracking {len(previous_events)} events. Monitoring for drops...", flush=True)

    while True:
        current_events = get_event_links()
        
        # Only compare if we got a valid 200 OK response on this specific check
        if current_events is not None:
            
            # Mathematical set difference: find links in current that are NOT in previous
            new_events = current_events - previous_events
            
            if new_events:
                print("🚨 NEW TICKETS DROPPED! 🚨", flush=True)
                for event in new_events:
                    data = {"content": f"🚨 **TIMEPIECE TICKETS LIVE!** 🚨\nDirect Link: {event}"}
                    requests.post(DISCORD_WEBHOOK, json=data)
                
                # Update our baseline so it doesn't spam you
                previous_events = current_events 
            else:
                print("Checked page successfully. No new drops.", flush=True)
                
        time.sleep(5)

if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    run_server()