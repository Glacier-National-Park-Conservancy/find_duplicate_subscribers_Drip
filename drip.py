"""Fetch all subscriber emails from the Drip API with bounded concurrency."""

import logging
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor

import requests

MAX_WORKERS = 10
REQUEST_TIMEOUT = 30
PER_PAGE = 1000

# Drip sometimes answers one page with a 504 while the rest load fine. Retry
# each page with growing waits, then give any page that still failed one more
# sequential pass after the others finish, when Drip is under less load.
MAX_ATTEMPTS = 5
BACKOFF_BASE = 2  # seconds; waits are 2, 4, 8, 16 (plus jitter), capped below
BACKOFF_CAP = 30
RETRY_PASS_DELAY = 60  # seconds to wait before the second pass
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

logger = logging.getLogger(__name__)


class DripEmailUtil:
    """Client for pulling every subscriber email out of a Drip account."""

    def __init__(self):
        self.token = os.environ.get("DRIP_TOKEN")
        self.account_id = os.environ.get("DRIP_ACCOUNT")
        self.base_url = "https://api.getdrip.com/v2"
        self.emails = []
        self.total_pages = 0
        self.total_emails = 0
        self.errors = []
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/vnd.api+json",
            }
        )

    def _page_url(self, page_number):
        return (
            f"{self.base_url}/{self.account_id}/subscribers"
            f"?page={page_number}&per_page={PER_PAGE}"
        )

    def get_all_emails(self):
        """Fetch every page of subscribers, raising if any page still fails."""
        self.get_first_page()

        if self.total_pages > 1:
            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
                for page_emails in executor.map(
                    self.get_page_emails, range(2, self.total_pages + 1)
                ):
                    self.emails.extend(page_emails)

        if self.errors:
            self._retry_failed_pages()

        if self.errors:
            raise RuntimeError(
                f"Failed to fetch {len(self.errors)} page(s): {sorted(self.errors)}"
            )

        logger.info(
            "%d emails were added to the list out of a total of %d",
            len(self.emails),
            self.total_emails,
        )

    def _retry_failed_pages(self):
        """Try each failed page once more, one at a time, after a pause."""
        failed = sorted(self.errors)
        self.errors = []
        logger.warning(
            "Retrying %d failed page(s) %s in %ds",
            len(failed),
            failed,
            RETRY_PASS_DELAY,
        )
        time.sleep(RETRY_PASS_DELAY)
        for page_number in failed:
            page_emails = self.get_page_emails(page_number)
            self.emails.extend(page_emails)
            if page_number not in self.errors:
                logger.info("Recovered page %d on the second pass", page_number)

    def _fetch_page(self, page_number):
        """GET one page, retrying transient failures; return its JSON or raise."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self.session.get(
                    self._page_url(page_number), timeout=REQUEST_TIMEOUT
                )
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                response = getattr(e, "response", None)
                status = response.status_code if response is not None else None
                retryable = status is None or status in RETRYABLE_STATUS
                if not retryable or attempt == MAX_ATTEMPTS:
                    raise
                delay = _retry_delay(attempt, response)
                logger.warning(
                    "Page %d attempt %d/%d failed (%s); retrying in %.0fs",
                    page_number,
                    attempt,
                    MAX_ATTEMPTS,
                    status or type(e).__name__,
                    delay,
                )
                time.sleep(delay)
        raise AssertionError("unreachable")

    def get_page_emails(self, page_number):
        """Fetch one page of subscriber emails; record the page in errors on failure."""
        try:
            data = self._fetch_page(page_number)
        except requests.exceptions.RequestException:
            logger.exception(
                "Failed to fetch page %d after %d attempts", page_number, MAX_ATTEMPTS
            )
            self.errors.append(page_number)
            return []

        if page_number % 10 == 0:
            logger.info("Added page %d", page_number)
        return [subscriber["email"] for subscriber in data["subscribers"]]

    def get_first_page(self):
        """Fetch page 1 and record the total page/email counts from its metadata."""
        try:
            data = self._fetch_page(1)
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"Error fetching subscriber emails: {e}") from e

        self.total_pages = data["meta"]["total_pages"]
        self.total_emails = data["meta"]["total_count"]
        self.emails = [subscriber["email"] for subscriber in data["subscribers"]]

        logger.info("Added page 1")

    def write_to_file(self, filename):
        """Write the fetched emails to a file, one per line (dev helper)."""
        with open(filename, "w", encoding="utf-8") as file:
            file.writelines(email + "\n" for email in self.emails)
        logger.info("Emails written to %s", filename)

    def read_emails_from_file(self, filename):
        """Load emails from a file instead of the API (dev helper)."""
        with open(filename, "r", encoding="utf-8") as file:
            self.emails = [line.strip() for line in file if line.strip()]


def _retry_delay(attempt, response):
    """Seconds to wait before the next attempt: Retry-After if given, else backoff."""
    if response is not None:
        retry_after = response.headers.get("Retry-After", "")
        if retry_after.isdigit():
            return min(int(retry_after), BACKOFF_CAP)
    backoff = min(BACKOFF_BASE**attempt, BACKOFF_CAP)
    return backoff + random.uniform(0, 1)


def retrieve_emails():
    """Fetch and return all subscriber emails from Drip."""
    drip_list = DripEmailUtil()
    drip_list.get_all_emails()
    # drip_list.read_emails_from_file('files/emails')
    return drip_list.emails
