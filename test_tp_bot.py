import unittest
from unittest.mock import patch, MagicMock
import requests
import tp_bot
from tp_bot import (
    app,
    get_event_links,
    extract_event_id,
    normalize_event_url,
    event_key,
    check_event_ticket_status,
    _process_pending_on_sale,
    _calculate_backoff,
    _record_failure_cycle,
    _record_success_cycle,
)


class TestTpBot(unittest.TestCase):
    @patch("tp_bot.scraper.get")
    def test_get_event_links_exception(self, mock_get):
        mock_get.side_effect = requests.exceptions.RequestException("Mocked connection error")

        result = get_event_links()

        self.assertIsNone(result)

    @patch("tp_bot.scraper.get")
    def test_get_event_links_success(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = """
        <html>
            <body>
                <a href="/event/123">Event 123</a>
                <a href="https://fixr.co/event/456">Event 456</a>
                <a href="/other/page">Other Page</a>
            </body>
        </html>
        """
        mock_get.return_value = mock_response

        result = get_event_links()

        expected_links = {
            "https://fixr.co/event/123",
            "https://fixr.co/event/456",
        }
        self.assertEqual(result, expected_links)
        self.assertEqual(mock_get.call_count, 2)

    @patch("tp_bot.scraper.get")
    def test_get_event_links_not_200(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_get.return_value = mock_response

        result = get_event_links()

        self.assertIsNone(result)

    @patch("tp_bot.scraper.get")
    def test_get_event_links_partial_failure(self, mock_get):
        resp_403 = MagicMock()
        resp_403.status_code = 403

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.text = '<a href="/event/cavern-999?lang=en-US">Cavern</a>'

        mock_get.side_effect = [resp_403, resp_200]

        result = get_event_links()

        self.assertEqual(result, {"https://fixr.co/event/cavern-999?lang=en-US"})
        self.assertEqual(mock_get.call_count, 2)

    def test_extract_event_id(self):
        self.assertEqual(
            extract_event_id("https://fixr.co/event/wednesday-1811-tickets-878770161?lang=en-US"),
            "878770161",
        )
        self.assertEqual(
            extract_event_id("https://fixr.co/event/123456"),
            "123456",
        )

    def test_normalize_event_url_and_key(self):
        url_with_query = "https://fixr.co/event/sketch-2711-tickets-396421649/?lang=en-US#top"
        url_clean = "https://fixr.co/event/sketch-2711-tickets-396421649"
        self.assertEqual(normalize_event_url(url_with_query), url_clean)
        self.assertEqual(event_key(url_with_query), "396421649")
        self.assertEqual(event_key(url_clean), "396421649")

    @patch("tp_bot.scraper.get")
    def test_check_event_ticket_status_on_sale_soon(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "id": 878770161,
            "name": "Wednesday 18.11",
            "sold_out": False,
            "tickets": [
                {
                    "id": 1387778,
                    "name": "Entry Strictly between 7 - 7:30pm",
                    "sold_out": False,
                    "not_yet_valid": True,
                    "expired": False,
                    "promo_code_required": False,
                }
            ],
        }
        mock_get.return_value = mock_response

        status, name = check_event_ticket_status(
            "https://fixr.co/event/wednesday-1811-tickets-878770161?lang=en-US"
        )
        self.assertEqual(status, "on_sale_soon")
        self.assertEqual(name, "Wednesday 18.11")

    @patch("tp_bot.scraper.get")
    def test_check_event_ticket_status_on_sale_now(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "id": 989990819,
            "name": "Boujee 17.11",
            "sold_out": False,
            "tickets": [
                {
                    "id": 1387024,
                    "name": "Entry strictly between 8 - 8:30pm",
                    "sold_out": False,
                    "not_yet_valid": False,
                    "expired": False,
                    "promo_code_required": False,
                }
            ],
        }
        mock_get.return_value = mock_response

        status, name = check_event_ticket_status(
            "https://fixr.co/event/boujee-1711-tickets-989990819?lang=en-US"
        )
        self.assertEqual(status, "on_sale")
        self.assertEqual(name, "Boujee 17.11")

    @patch("tp_bot.scraper.get")
    def test_check_event_ticket_status_promo_only(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "id": 221328723,
            "name": "DB: Cavern Tuesday",
            "sold_out": False,
            "tickets": [
                {
                    "id": 1388318,
                    "name": "Standard",
                    "sold_out": True,
                    "not_yet_valid": False,
                    "expired": False,
                    "promo_code_required": True,
                },
                {
                    "id": 1388319,
                    "name": "Rep Tickets",
                    "sold_out": False,
                    "not_yet_valid": False,
                    "expired": False,
                    "promo_code_required": True,
                },
            ],
        }
        mock_get.return_value = mock_response

        status, name = check_event_ticket_status("https://fixr.co/event/db-cavern-221328723")
        self.assertEqual(status, "promo_only")
        self.assertEqual(name, "DB: Cavern Tuesday")

    @patch("tp_bot.scraper.get")
    def test_check_event_ticket_status_promo_plus_on_sale_soon(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "id": 555555,
            "name": "Mixed Release Event",
            "sold_out": False,
            "tickets": [
                {
                    "id": 1,
                    "name": "Rep Promo Ticket",
                    "sold_out": False,
                    "not_yet_valid": False,
                    "expired": False,
                    "promo_code_required": True,
                },
                {
                    "id": 2,
                    "name": "General Release",
                    "sold_out": False,
                    "not_yet_valid": True,
                    "expired": False,
                    "promo_code_required": False,
                },
            ],
        }
        mock_get.return_value = mock_response

        status, name = check_event_ticket_status("https://fixr.co/event/mixed-555555")
        self.assertEqual(status, "on_sale_soon")
        self.assertEqual(name, "Mixed Release Event")

    @patch("tp_bot.scraper.get")
    def test_check_event_ticket_status_sold_out(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "id": 111,
            "name": "Sold Out Event",
            "sold_out": True,
            "tickets": [
                {
                    "id": 1,
                    "name": "Standard",
                    "sold_out": True,
                    "not_yet_valid": False,
                    "expired": False,
                    "promo_code_required": False,
                }
            ],
        }
        mock_get.return_value = mock_response

        status, name = check_event_ticket_status("https://fixr.co/event/sold-out-111")
        self.assertEqual(status, "sold_out")
        self.assertEqual(name, "Sold Out Event")

    def test_home_and_status_endpoints(self):
        client = app.test_client()

        home_resp = client.get("/")
        self.assertEqual(home_resp.status_code, 200)
        self.assertIn("Fixr Bot Status:", home_resp.get_data(as_text=True))

        head_resp = client.head("/")
        self.assertEqual(head_resp.status_code, 200)

        status_resp = client.get("/status")
        self.assertEqual(status_resp.status_code, 200)
        payload = status_resp.get_json()
        for expected_key in (
            "status",
            "started_at",
            "baseline_established",
            "last_check_at",
            "last_success_at",
            "consecutive_failures",
            "last_error",
            "url_status",
            "tracked_events",
            "pending_on_sale",
            "webhook_configured",
        ):
            self.assertIn(expected_key, payload)
        self.assertNotIn("block_alert_sent", payload)

    @patch("tp_bot.check_event_ticket_status")
    def test_pending_on_sale_survives_transient_miss(self, mock_status):
        mock_status.return_value = ("on_sale_soon", "Wednesday")
        pending = {
            "878770161": {
                "url": "https://fixr.co/event/wednesday-878770161",
                "misses": 0,
                "sold_out_count": 0,
            }
        }
        # Event absent for one cycle should NOT wipe it out
        _process_pending_on_sale(pending, current_by_id={}, all_succeeded=True)
        self.assertIn("878770161", pending)
        self.assertEqual(pending["878770161"]["misses"], 1)

    def test_calculate_backoff(self):
        self.assertEqual(_calculate_backoff(0), tp_bot.BASE_POLL_INTERVAL)
        self.assertEqual(_calculate_backoff(1), tp_bot.BASE_POLL_INTERVAL)
        self.assertGreaterEqual(_calculate_backoff(3), _calculate_backoff(2))
        self.assertLessEqual(_calculate_backoff(20), tp_bot.MAX_BACKOFF_SECONDS)

    @patch("tp_bot._is_webhook_configured", return_value=True)
    @patch("tp_bot.send_discord_notification")
    def test_record_failure_and_success_cycles_never_notify_discord(self, mock_notify, _mock_wh):
        runtime = {"consecutive_failures": 0}
        for _ in range(10):
            _record_failure_cycle(runtime, "HTTP 403")
        self.assertEqual(runtime["consecutive_failures"], 10)
        _record_success_cycle(runtime)
        self.assertEqual(runtime["consecutive_failures"], 0)
        mock_notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
