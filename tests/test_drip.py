"""Tests for Drip page fetching: transient failures are retried, real ones raise."""

import pytest
import requests

import drip


class FakeResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=self)

    def json(self):
        return self._payload


def page(n, total_pages=3):
    return FakeResponse(
        200,
        {
            "meta": {"total_pages": total_pages, "total_count": total_pages},
            "subscribers": [{"email": f"user{n}@example.com"}],
        },
    )


class FakeSession:
    """Answers each page from a per-page script of responses, then succeeds."""

    def __init__(self, scripts, total_pages=3):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.total_pages = total_pages
        self.calls = {}

    def get(self, url, timeout):
        n = int(url.split("page=")[1].split("&")[0])
        self.calls[n] = self.calls.get(n, 0) + 1
        script = self.scripts.get(n)
        if script:
            item = script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return page(n, self.total_pages)


@pytest.fixture
def sleeps(monkeypatch):
    waits = []
    monkeypatch.setattr(drip.time, "sleep", waits.append)
    return waits


def client(session):
    util = drip.DripEmailUtil()
    util.session = session
    return util


def test_transient_504_is_retried(sleeps):
    session = FakeSession({2: [FakeResponse(504), FakeResponse(504)]})
    util = client(session)
    util.get_all_emails()
    assert sorted(util.emails) == [f"user{n}@example.com" for n in (1, 2, 3)]
    assert session.calls[2] == 3


def test_connection_error_is_retried(sleeps):
    session = FakeSession({3: [requests.exceptions.ConnectionError("reset")]})
    util = client(session)
    util.get_all_emails()
    assert len(util.emails) == 3


def test_page_that_exhausts_retries_recovers_on_second_pass(sleeps):
    session = FakeSession({2: [FakeResponse(504)] * drip.MAX_ATTEMPTS})
    util = client(session)
    util.get_all_emails()
    assert len(util.emails) == 3
    assert util.errors == []
    assert session.calls[2] == drip.MAX_ATTEMPTS + 1
    assert drip.RETRY_PASS_DELAY in sleeps


def test_page_failing_both_passes_raises(sleeps):
    session = FakeSession({2: [FakeResponse(504)] * (2 * drip.MAX_ATTEMPTS)})
    util = client(session)
    with pytest.raises(RuntimeError, match=r"\[2\]"):
        util.get_all_emails()


def test_client_error_is_not_retried(sleeps):
    session = FakeSession({2: [FakeResponse(401)] * 2})
    util = client(session)
    with pytest.raises(RuntimeError):
        util.get_all_emails()
    # One try in the pool, one on the second pass: no backoff retries.
    assert session.calls[2] == 2


def test_first_page_is_retried(sleeps):
    session = FakeSession({1: [FakeResponse(503)]})
    util = client(session)
    util.get_all_emails()
    assert len(util.emails) == 3


def test_retry_after_header_is_honoured(sleeps):
    session = FakeSession({2: [FakeResponse(429, headers={"Retry-After": "7"})]})
    util = client(session)
    util.get_all_emails()
    assert 7 in sleeps


def test_backoff_grows_and_is_capped():
    delays = [drip._retry_delay(a, None) for a in range(1, 8)]
    assert 2 <= delays[0] < 3
    assert 4 <= delays[1] < 5
    assert all(d <= drip.BACKOFF_CAP + 1 for d in delays)
