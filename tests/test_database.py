"""
Tests for database operations, with a focus on making sure an ad is only ever
alerted on once even when several search URLs return it.
"""

import pytest
from sqlalchemy import create_engine

from conftest import ListingModel
from database.db_manager import DatabaseManager


def make_listing(cl_id, title="Test Item", location="Test City"):
    """Build a listing the way the scraper does."""
    return ListingModel(
        link=f"https://example.craigslist.org/zip/d/test-item/{cl_id}.html",
        title=title,
        cl_id=cl_id,
        time_posted="5 mins ago",
        location=location,
        time_scraped="2023-01-01 12:00:00",
    )


@pytest.fixture
def db(mock_logger):
    """A DatabaseManager backed by a throwaway in-memory SQLite database."""
    engine = create_engine("sqlite://")
    ListingModel.metadata.create_all(engine)
    return DatabaseManager(engine, ListingModel, logger=mock_logger)


class TestSaveNewListings:
    """Test deduplication on save."""

    def test_saves_new_listings(self, db):
        assert db.save_new_listings([make_listing("111"), make_listing("222")]) == 2
        assert db.get_listing_count() == 2

    def test_skips_listings_already_in_database(self, db):
        db.save_new_listings([make_listing("111")])

        assert db.save_new_listings([make_listing("111")]) == 0
        assert db.get_listing_count() == 1

    def test_skips_duplicates_within_a_single_batch(self, db):
        """Overlapping search radiuses can return the same ad twice at once."""
        batch = [make_listing("111"), make_listing("111"), make_listing("222")]

        assert db.save_new_listings(batch) == 2
        assert db.get_listing_count() == 2

    def test_empty_list_is_a_noop(self, db):
        assert db.save_new_listings([]) == 0


class TestPendingAlerts:
    """Test the notified flag driving alert selection."""

    def test_new_listings_start_unnotified(self, db):
        db.save_new_listings([make_listing("111"), make_listing("222")])

        pending = db.get_pending_alert_listings([])

        assert {listing.cl_id for listing in pending} == {"111", "222"}
        assert all(listing.notified is False for listing in pending)

    def test_notified_listings_are_not_returned_again(self, db):
        db.save_new_listings([make_listing("111"), make_listing("222")])

        first_pass = db.get_pending_alert_listings([])
        db.mark_listings_notified(first_pass)

        assert db.get_pending_alert_listings([]) == []

    def test_ad_scraped_under_a_second_url_is_not_re_alerted(self, db):
        """The bug this column exists to fix."""
        db.save_new_listings([make_listing("111")])
        db.mark_listings_notified(db.get_pending_alert_listings([]))

        # Same ad comes back from a different URL whose radius overlaps
        db.save_new_listings([make_listing("111")])

        assert db.get_pending_alert_listings([]) == []

    def test_undelivered_listings_stay_pending(self, db):
        db.save_new_listings([make_listing("111"), make_listing("222")])

        pending = db.get_pending_alert_listings([])
        delivered = [listing for listing in pending if listing.cl_id == "111"]
        db.mark_listings_notified(delivered)

        still_pending = db.get_pending_alert_listings([])
        assert [listing.cl_id for listing in still_pending] == ["222"]

    def test_mark_listings_notified_with_empty_list(self, db):
        assert db.mark_listings_notified([]) == 0

    def test_filtered_listings_are_excluded(self, db):
        db.save_new_listings([
            make_listing("111", title="Free dirt"),
            make_listing("222", title="Free bricks"),
        ])

        conditions = [ListingModel.title.like("%dirt%")]
        pending = db.get_pending_alert_listings(conditions)

        assert [listing.cl_id for listing in pending] == ["222"]


class TestSuppression:
    """Test marking listings as notified without sending anything."""

    def test_suppress_all_pending(self, db):
        db.save_new_listings([make_listing("111"), make_listing("222")])

        assert db.suppress_all_pending_listings() == 2
        assert db.get_pending_alert_listings([]) == []

    def test_suppress_all_pending_is_idempotent(self, db):
        db.save_new_listings([make_listing("111")])
        db.suppress_all_pending_listings()

        assert db.suppress_all_pending_listings() == 0

    def test_suppress_filtered_only_touches_matches(self, db):
        db.save_new_listings([
            make_listing("111", title="Free dirt"),
            make_listing("222", title="Free bricks"),
        ])

        conditions = [ListingModel.title.like("%dirt%")]
        assert db.suppress_filtered_listings(conditions) == 1

        remaining = db.get_pending_alert_listings([])
        assert [listing.cl_id for listing in remaining] == ["222"]

    def test_suppress_filtered_with_no_filters_suppresses_nothing(self, db):
        """Guards against wiping the queue when no filters are configured."""
        db.save_new_listings([make_listing("111"), make_listing("222")])

        assert db.suppress_filtered_listings([]) == 0
        assert len(db.get_pending_alert_listings([])) == 2
