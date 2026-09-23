import unittest
from unittest.mock import patch, MagicMock
from tp_bot import get_event_links

class TestTpBot(unittest.TestCase):
    @patch('tp_bot.scraper')
    def test_get_event_links_non_200_status(self, mock_scraper):
        # Create a mock response
        mock_response = MagicMock()
        mock_response.status_code = 403

        # Set the mock scraper to return the mock response
        mock_scraper.get.return_value = mock_response

        # Call the function
        result = get_event_links()

        # Assert the result is None
        self.assertIsNone(result)

if __name__ == '__main__':
    unittest.main()
