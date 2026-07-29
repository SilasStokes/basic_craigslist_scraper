"""
End-to-end tests for the alerting loop.

These wire a real DatabaseManager (over in-memory SQLite) into the application
and stub out only the browser and the alert transport, so the "one ad, one
alert" guarantee is exercised the way it runs in production.
"""

import pytest
from unittest.mock import Mock

from conftest import ListingModel
from core.scraper_app import CraigslistScraperApp
from models import Config


class FakeScraper:
    """Stands in for the Selenium scraper, returning canned results per URL."""

    def __init__(self):
        # url -> list of cl_ids that URL currently returns
        self.results = {}

    def scrape_url(self, url, timestamp, db_model_class):
        return [
            db_model_class(
                link=f"https://example.craigslist.org/zip/d/item/{cl_id}.html",
                title=f"Item {cl_id}",
                cl_id=cl_id,
                time_posted="5 mins ago",
                location="Test City",
                time_scraped=timestamp,
            )
            for cl_id in self.results.get(url, [])
        ]


class RecordingSender:
    """Alert sender that records every listing it is handed."""

    def __init__(self):
        self.sent = []

    def send_alert(self, listing):
        self.sent.append(listing.cl_id)


@pytest.fixture
def app(mock_logger):
    """Application wired to a throwaway SQLite database, with no real I/O."""
    from sqlalchemy import create_engine

    engine = create_engine("sqlite://")

    config = Config(
        urls=[
            "https://sfbay.craigslist.org/search/zip",
            "https://sacramento.craigslist.org/search/zip",
        ],
        filters=[],
        send_email_alerts=False,
        send_sms_alerts=False,
        send_discord_alerts=False,
    )

    app = CraigslistScraperApp(
        config=config,
        engine=engine,
        db_model_class=ListingModel,
        logger=mock_logger,
    )

    app.scraper = FakeScraper()
    app.sleep_manager.sleep_random = Mock()

    # Sleeping is stubbed out, so hand each cycle its own timestamp the way a
    # real 45-90s gap between cycles would. Without this the cycles all land in
    # the same second and timestamp collisions would mask real bugs.
    clock = iter(f"2023-01-01 12:{minute:02d}:00" for minute in range(60))
    app.sleep_manager.get_current_timestamp = lambda *a, **k: next(clock)

    app.sender = RecordingSender()
    app.alert_manager.add_sender(app.sender)

    return app


URL_A = "https://sfbay.craigslist.org/search/zip"
URL_B = "https://sacramento.craigslist.org/search/zip"


class TestNoAdBleedBetweenLinks:
    """Overlapping search radiuses must not produce duplicate alerts."""

    def test_initial_cycle_sends_nothing(self, app):
        app.scraper.results = {URL_A: ["1", "2"], URL_B: ["2", "3"]}

        app.run_single_cycle(initial_loop=True)

        assert app.sender.sent == []
        assert app.database.get_listing_count() == 3

    def test_overlapping_urls_alert_once_per_ad(self, app):
        app.scraper.results = {URL_A: [], URL_B: []}
        app.run_single_cycle(initial_loop=True)

        # Ad "99" is inside the radius of both configured URLs
        app.scraper.results = {URL_A: ["99"], URL_B: ["99"]}
        app.run_single_cycle()

        assert app.sender.sent == ["99"]

    def test_ad_is_not_re_alerted_on_later_cycles(self, app):
        app.scraper.results = {URL_A: [], URL_B: []}
        app.run_single_cycle(initial_loop=True)

        app.scraper.results = {URL_A: ["99"], URL_B: ["99"]}
        app.run_single_cycle()
        app.run_single_cycle()
        app.run_single_cycle()

        assert app.sender.sent == ["99"]

    def test_only_genuinely_new_ads_alert(self, app):
        app.scraper.results = {URL_A: ["1"], URL_B: ["1"]}
        app.run_single_cycle(initial_loop=True)

        app.scraper.results = {URL_A: ["1", "2"], URL_B: ["1", "2"]}
        app.run_single_cycle()

        app.scraper.results = {URL_A: ["1", "2", "3"], URL_B: ["2", "3"]}
        app.run_single_cycle()

        assert app.sender.sent == ["2", "3"]


class TestDeliveryFailures:
    """A listing that could not be delivered must be retried, not dropped."""

    def test_failed_alert_is_retried_next_cycle(self, app):
        app.scraper.results = {URL_A: [], URL_B: []}
        app.run_single_cycle(initial_loop=True)

        failing_sender = Mock()
        failing_sender.send_alert.side_effect = Exception("webhook down")
        app.alert_manager.alert_senders = [failing_sender]

        app.scraper.results = {URL_A: ["99"], URL_B: []}
        app.run_single_cycle()

        # Transport recovers
        app.alert_manager.alert_senders = [app.sender]
        app.run_single_cycle()

        assert app.sender.sent == ["99"]

    def test_listing_saved_before_a_crash_still_alerts(self, app):
        """A cycle that dies between saving and alerting must not lose the ad."""
        app.scraper.results = {URL_A: [], URL_B: []}
        app.run_single_cycle(initial_loop=True)

        # Save happens, then the cycle dies before process_pending_alerts runs
        app.scraper.results = {URL_A: ["55"], URL_B: []}
        app.scrape_single_url(URL_A, app.sleep_manager.get_current_timestamp())

        app.scraper.results = {URL_A: [], URL_B: []}
        app.run_single_cycle()

        assert app.sender.sent == ["55"]

    def test_no_senders_configured_does_not_build_a_backlog(self, app):
        app.alert_manager.alert_senders = []

        app.scraper.results = {URL_A: ["1"], URL_B: ["2"]}
        app.run_single_cycle(initial_loop=True)

        app.scraper.results = {URL_A: ["3"], URL_B: ["4"]}
        app.run_single_cycle()
        app.run_single_cycle()

        assert app.database.get_pending_alert_listings([]) == []
