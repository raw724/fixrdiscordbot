import unittest
from unittest.mock import patch, MagicMock
import requests
from tp_bot import get_event_links

class TestTpBot(unittest.TestCase):
    @patch('tp_bot.scraper.get')
    def test_get_event_links_exception(self, mock_get):
        # Configure the mock to raise requests.exceptions.RequestException
        mock_get.side_effect = requests.exceptions.RequestException("Mocked connection error")

        # Call the function
        result = get_event_links()

        # Verify it returns None
        self.assertIsNone(result)

    @patch('tp_bot.scraper.get')
    def test_get_event_links_success(self, mock_get):
        # Configure a successful response with some HTML containing links
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '''
        <html>
            <body>
                <a href="/event/123">Event 123</a>
                <a href="https://fixr.co/event/456">Event 456</a>
                <a href="/other/page">Other Page</a>
            </body>
        </html>
        '''
        mock_get.return_value = mock_response

        # Call the function
        result = get_event_links()

        # Verify it returns the correct formatted links
        expected_links = {
            "https://fixr.co/event/123",
            "https://fixr.co/event/456"
        }
        self.assertEqual(result, expected_links)
        self.assertEqual(mock_get.call_count, 2)

    @patch('tp_bot.scraper.get')
    def test_get_event_links_not_200(self, mock_get):
        # Configure a non-200 response
        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_get.return_value = mock_response

        # Call the function
        result = get_event_links()

        # Verify it returns None
        self.assertIsNone(result)

if __name__ == '__main__':
    unittest.main()
