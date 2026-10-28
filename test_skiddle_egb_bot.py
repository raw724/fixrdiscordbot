import json
import unittest
from unittest.mock import patch, MagicMock
import requests
from skiddle_egb_bot import get_skiddle_egb_events, parse_skiddle_egb_signals


class TestSkiddleEgbBot(unittest.TestCase):
    def test_parse_skiddle_egb_signals_waiting_list_no_drop(self):
        next_data = {
            "props": {
                "pageProps": {
                    "brand": {"meta": {"upcomingEvents": 0}, "eventsCount": 0},
                    "event": {
                        "id": 42004266,
                        "eventName": "The Enchanted Garden Ball",
                        "link": "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266/",
                        "ticketStatusText": "Waiting List",
                        "tickets": 1,
                    },
                }
            }
        }
        html = f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></body></html>'
        result = parse_skiddle_egb_signals(
            "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266/",
            html,
        )
        self.assertEqual(result, set())

    def test_parse_skiddle_egb_signals_on_sale(self):
        next_data = {
            "props": {
                "pageProps": {
                    "event": {
                        "id": 42004266,
                        "eventName": "The Enchanted Garden Ball",
                        "link": "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266/",
                        "ticketStatusText": "Buy Tickets",
                        "tickets": 1,
                    }
                }
            }
        }
        html = (
            f'<html><body>'
            f'<a href="/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266/">EGB</a>'
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script>'
            f'</body></html>'
        )
        result = parse_skiddle_egb_signals(
            "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266/",
            html,
        )
        self.assertIn(
            "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266",
            result,
        )
        self.assertIn(
            "https://www.skiddle.com/whats-on/Exeter/Shobrooke-Park/The-Enchanted-Garden-Ball/42004266#status-buy-tickets",
            result,
        )

    @patch("skiddle_egb_bot.skiddle_scraper.get")
    def test_get_skiddle_egb_events_error_returns_none(self, mock_get):
        mock_get.side_effect = requests.exceptions.RequestException("Connection error")
        self.assertIsNone(get_skiddle_egb_events())


if __name__ == "__main__":
    unittest.main()
