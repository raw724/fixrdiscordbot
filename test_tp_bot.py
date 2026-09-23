import pytest
from tp_bot import app, get_event_links

@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client

def test_home_route(client):
    response = client.get('/')
    assert response.status_code == 200
    assert response.data.decode('utf-8') == "Beast Bot is running!"

def test_get_event_links_success(mocker):
    mock_get = mocker.patch('tp_bot.scraper.get')

    class MockResponse:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

    html_content = '''
    <html>
        <body>
            <a href="/event/123">Relative Event Link</a>
            <a href="https://fixr.co/event/456">Absolute Event Link</a>
            <a href="/other/789">Not An Event</a>
            <a href="http://example.com/event/999">Other Domain Event</a>
            <a>Missing Href</a>
        </body>
    </html>
    '''

    mock_get.return_value = MockResponse(status_code=200, text=html_content)

    links = get_event_links()

    assert links is not None
    assert len(links) == 3
    assert "https://fixr.co/event/123" in links
    assert "https://fixr.co/event/456" in links
    assert "http://example.com/event/999" in links

def test_get_event_links_non_200(mocker):
    mock_get = mocker.patch('tp_bot.scraper.get')

    class MockResponse:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

    mock_get.return_value = MockResponse(status_code=403, text="Forbidden")

    links = get_event_links()

    assert links is None

def test_get_event_links_exception(mocker):
    mock_get = mocker.patch('tp_bot.scraper.get')
    mock_get.side_effect = Exception("Connection Timeout")

    links = get_event_links()

    assert links is None
