import requests
import time
import threading
from bs4 import BeautifulSoup
from flask import Flask

app = Flask(__name__)
@app.route('/')
def home():
    return "Timepiece Bot is running!"

def run_server():
    app.run(host="0.0.0.0", port=8080)

FIXR_URL = "https://fixr.co/organiser/timepiece"
DISCORD_WEBHOOK = "https://discordapp.com/api/webhooks/1549388340279775273/nUFqUUDKM19Oh1FDSkXGbOuSAg6syb9MYx4rKs5totlwh6ObA8FkgprN3rm8f1DFfVjQ"

def get_event_count():
    headers = {'User-Agent': 'Mozilla/5.0'}
    response = requests.get(FIXR_URL, headers=headers)
    soup = BeautifulSoup(response.text, 'html.parser')
    events = soup.find_all('a', href=True)
    ticket_links = [a for a in events if '/event/' in a['href']]
    return len(set(ticket_links))

def bot_loop():
    previous_count = get_event_count()
    while True:
        try:
            current_count = get_event_count()
            if current_count > previous_count:
                data = {"content": f"🚨 **TIMEPIECE TICKETS LIVE!** 🚨\n{FIXR_URL}"}
                requests.post(DISCORD_WEBHOOK, json=data)
                previous_count = current_count 
        except:
            pass
        time.sleep(5)

if __name__ == "__main__":
    threading.Thread(target=bot_loop).start()
    run_server()
