"""
Alembic environment for the Craigslist scraper.

Listing tables are created dynamically (``cl_table_<config name>``), one per
config file, so there is no single static MetaData to autogenerate against.
Migrations here are hand written and discover the listing tables at runtime -
see ``migrations/versions/`` for the pattern.
"""

from logging.config import fileConfig

from alembic import context

from models import get_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Autogenerate is intentionally unsupported: the listing tables are built at
# runtime by models.get_db(), so a static metadata comparison would try to drop
# every table it does not know about.
target_metadata = None

# Listing tables all share this prefix. Migrations import it to find the tables
# they need to touch.
LISTING_TABLE_PREFIX = "cl_table_"


def run_migrations_offline() -> None:
    """Run migrations without a DBAPI connection, emitting SQL to stdout."""
    url = get_engine().url.render_as_string(hide_password=False)

    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against a live database connection."""
    connectable = config.attributes.get("connection", None)

    if connectable is None:
        engine = get_engine()
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    else:
        context.configure(connection=connectable, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
