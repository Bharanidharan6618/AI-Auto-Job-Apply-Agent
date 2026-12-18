import threading

import pytest

from app.automation import mock_site


@pytest.fixture(autouse=True)
def clear_mock_submissions():
    mock_site.SUBMISSIONS.clear()
    yield


@pytest.fixture(scope="session")
def site():
    """The local fake employer website."""
    server = mock_site.start_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="session")
def need_browser():
    """Skips browser tests when Playwright or its browser is not installed."""
    try:
        from playwright.sync_api import sync_playwright

        from app.automation.runner import _launch

        with sync_playwright() as pw:
            _launch(pw).close()
    except Exception as exc:
        pytest.skip(f"Playwright browser not available ({type(exc).__name__})")