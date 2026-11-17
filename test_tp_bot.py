import unittest
from unittest.mock import patch, MagicMock
import requests
from tp_bot import (
    get_event_links,
    extract_event_id,
    check_event_ticket_status,
)


class TestTpBot(unittest.TestCase):
    @patch("tp_bot.scraper.get")
    def test_get_event_links_exception(self, mock_get):
        # Configure the mock to raise requests.exceptions.RequestException
        mock_get.side_effect = requests.exceptions.RequestException("Mocked connection error")

        # Call the function
        result = get_event_links()

        # Verify it returns None
        self.assertIsNone(result)

    @patch("tp_bot.scraper.get")
    def test_get_event_links_success(self, mock_get):
        # Configure a successful response with some HTML containing links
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

        # Call the function
        result = get_event_links()

        # Verify it returns the correct formatted links
        expected_links = {
            "https://fixr.co/event/123",
            "https://fixr.co/event/456",
        }
        self.assertEqual(result, expected_links)
        self.assertEqual(mock_get.call_count, 2)

    @patch("tp_bot.scraper.get")
    def test_get_event_links_not_200(self, mock_get):
        # Configure a non-200 response
        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_get.return_value = mock_response

        # Call the function
        result = get_event_links()

        # Verify it returns None
        self.assertIsNone(result)

    def test_extract_event_id(self):
        self.assertEqual(
            extract_event_id("https://fixr.co/event/wednesday-1811-tickets-878770161?lang=en-US"),
            "878770161",
        )
        self.assertEqual(
            extract_event_id("https://fixr.co/event/123456"),
            "123456",
        )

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


if __name__ == "__main__":
    unittest.main()
