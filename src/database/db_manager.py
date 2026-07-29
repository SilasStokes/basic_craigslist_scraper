"""
Database operations module for managing Craigslist listings.
Handles database connections, queries, and CRUD operations.
"""

import logging
from typing import List, Optional

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from exceptions import DatabaseError


class DatabaseManager:
    """Manages database operations for Craigslist listings."""
    
    def __init__(self, engine, db_model_class, logger: Optional[logging.Logger] = None):
        """
        Initialize the database manager.
        
        Args:
            engine: SQLAlchemy engine instance
            db_model_class: Database model class for listings
            logger: Optional logger instance
        """
        self.engine = engine
        self.db_model = db_model_class
        self.logger = logger or logging.getLogger(__name__)
    
    def create_tables(self) -> None:
        """
        Create database tables if they don't exist.
        
        Raises:
            DatabaseError: If table creation fails
        """
        try:
            self.logger.info("Creating database tables")
            self.db_model.metadata.create_all(self.engine)
            self.logger.success("Database tables created successfully")
        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to create database tables: {e}")
    
    def save_new_listings(self, listings: List) -> int:
        """
        Save new listings to the database, avoiding duplicates.
        
        Args:
            listings: List of listing objects to save
            
        Returns:
            Number of new listings saved
            
        Raises:
            DatabaseError: If database operation fails
        """
        if not listings:
            self.logger.info("No listings to save")
            return 0
        
        try:
            new_items_count = 0
            seen_cl_ids = set()

            with Session(self.engine) as session:
                for listing in listings:
                    # Overlapping search radiuses can surface the same ad more
                    # than once within a single batch.
                    if listing.cl_id in seen_cl_ids:
                        self.logger.debug(f"Skipping duplicate listing: {listing.title}")
                        continue

                    # Check if listing already exists
                    existing_query = select(self.db_model).where(
                        self.db_model.cl_id == listing.cl_id
                    )
                    existing_listing = session.scalars(existing_query).first()

                    if not existing_listing:
                        self.logger.debug(f"Adding new listing: {listing.title}")
                        session.add(listing)
                        seen_cl_ids.add(listing.cl_id)
                        new_items_count += 1
                    else:
                        self.logger.debug(f"Skipping duplicate listing: {listing.title}")

                if new_items_count > 0:
                    self.logger.info(f"Committing {new_items_count} new items to database")
                    session.commit()
                    self.logger.success(f"Successfully saved {new_items_count} new listings")
                else:
                    self.logger.info("No new listings to commit")
            
            return new_items_count
            
        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to save listings to database: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error saving listings: {e}")
    
    def get_pending_alert_listings(self, filter_conditions: List) -> List:
        """
        Get listings that have never been alerted on and are not excluded by filters.

        This deliberately does not key off the scrape timestamp. When two
        configured URLs have overlapping search radiuses the same ad is scraped
        under both, and a listing that failed to send should be retried on the
        next cycle rather than silently dropped.

        Args:
            filter_conditions: List of SQLAlchemy filter conditions to exclude

        Returns:
            List of listings that should trigger alerts

        Raises:
            DatabaseError: If database query fails
        """
        try:
            with Session(self.engine) as session:
                query = select(self.db_model).where(
                    self.db_model.notified.is_(False)
                )

                if filter_conditions:
                    query = query.where(~or_(*filter_conditions))

                query = query.order_by(self.db_model.id)

                listings = list(session.scalars(query))

                self.logger.info(f"Found {len(listings)} listings pending alerts")
                return listings

        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to query pending listings: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error querying listings: {e}")

    def mark_listings_notified(self, listings: List) -> int:
        """
        Flag listings as already alerted on so they are never sent twice.

        Args:
            listings: Listing objects that were successfully delivered

        Returns:
            Number of rows updated

        Raises:
            DatabaseError: If database operation fails
        """
        cl_ids = [listing.cl_id for listing in listings]

        if not cl_ids:
            return 0

        try:
            with Session(self.engine) as session:
                result = session.execute(
                    update(self.db_model)
                    .where(self.db_model.cl_id.in_(cl_ids))
                    .values(notified=True)
                    .execution_options(synchronize_session=False)
                )
                session.commit()

                self.logger.info(f"Marked {result.rowcount} listings as notified")
                return result.rowcount

        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to mark listings as notified: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error marking listings: {e}")

    def suppress_filtered_listings(self, filter_conditions: List) -> int:
        """
        Mark pending listings that match a filter as notified without sending.

        Without this, filtered-out ads sit in the pending queue forever and get
        re-evaluated on every cycle - and would all fire at once if the user
        ever removed the filter word that was excluding them.

        Args:
            filter_conditions: List of SQLAlchemy filter conditions

        Returns:
            Number of rows suppressed (0 if no filters are configured)

        Raises:
            DatabaseError: If database operation fails
        """
        if not filter_conditions:
            return 0

        try:
            with Session(self.engine) as session:
                result = session.execute(
                    update(self.db_model)
                    .where(
                        self.db_model.notified.is_(False),
                        or_(*filter_conditions)
                    )
                    .values(notified=True)
                    .execution_options(synchronize_session=False)
                )
                session.commit()

                if result.rowcount:
                    self.logger.info(
                        f"Suppressed {result.rowcount} filtered listings"
                    )
                return result.rowcount

        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to suppress filtered listings: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error suppressing listings: {e}")

    def suppress_all_pending_listings(self) -> int:
        """
        Mark every pending listing as notified without sending any alerts.

        Used on the first cycle after startup so the user is not blasted with
        the entire existing board.

        Returns:
            Number of rows suppressed

        Raises:
            DatabaseError: If database operation fails
        """
        try:
            with Session(self.engine) as session:
                result = session.execute(
                    update(self.db_model)
                    .where(self.db_model.notified.is_(False))
                    .values(notified=True)
                    .execution_options(synchronize_session=False)
                )
                session.commit()

                self.logger.info(
                    f"Suppressed {result.rowcount} pending listings without alerting"
                )
                return result.rowcount

        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to suppress pending listings: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error suppressing listings: {e}")


    def get_listing_count(self) -> int:
        """
        Get the total count of listings in the database.
        
        Returns:
            Total number of listings
            
        Raises:
            DatabaseError: If database query fails
        """
        try:
            with Session(self.engine) as session:
                count = session.query(self.db_model).count()
                return count
        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to get listing count: {e}")
    
    def cleanup_old_listings(self, days_to_keep: int = 30) -> int:
        """
        Remove listings older than specified number of days.
        
        Args:
            days_to_keep: Number of days to keep listings
            
        Returns:
            Number of listings removed
            
        Raises:
            DatabaseError: If database operation fails
        """
        try:
            from datetime import datetime, timedelta
            
            cutoff_date = datetime.now() - timedelta(days=days_to_keep)
            cutoff_str = cutoff_date.strftime('%Y-%m-%d %H:%M:%S')
            
            with Session(self.engine) as session:
                # Delete old listings
                deleted_count = session.query(self.db_model).filter(
                    self.db_model.time_scraped < cutoff_str
                ).delete()
                
                session.commit()
                
                self.logger.info(f"Cleaned up {deleted_count} old listings")
                return deleted_count
                
        except SQLAlchemyError as e:
            raise DatabaseError(f"Failed to cleanup old listings: {e}")
        except Exception as e:
            raise DatabaseError(f"Unexpected error during cleanup: {e}")