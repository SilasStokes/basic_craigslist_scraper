"""Add notified flag to listing tables

Stops the same ad being alerted on more than once when several configured URLs
have overlapping search radiuses. Alerting keys off this column instead of the
scrape timestamp.

Existing rows are backfilled to ``true``: they predate the column, were already
alerted on under the old timestamp-based logic, and should not be re-sent.

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2023-07-16 12:00:00.000000

"""
from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1b2c3d4e5f6'
down_revision = None
branch_labels = None
depends_on = None

LISTING_TABLE_PREFIX = 'cl_table_'
COLUMN_NAME = 'notified'


def _listing_tables(inspector):
    """Every dynamically created listing table in the database."""
    return [
        name for name in inspector.get_table_names()
        if name.startswith(LISTING_TABLE_PREFIX)
    ]


def _column_names(inspector, table):
    return {column['name'] for column in inspector.get_columns(table)}


def _index_name(table):
    return f'ix_{table}_{COLUMN_NAME}'


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            'This migration inspects the database to find the dynamically '
            'named cl_table_* listing tables, so --sql/offline mode is not '
            'supported. Run "alembic upgrade head" against a live database.'
        )

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for table in _listing_tables(inspector):
        if COLUMN_NAME in _column_names(inspector, table):
            continue

        op.add_column(
            table,
            sa.Column(
                COLUMN_NAME,
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )

        # Rows that already exist were alerted on before this column existed.
        op.execute(
            sa.text(f'UPDATE "{table}" SET {COLUMN_NAME} = true')
        )

        op.create_index(_index_name(table), table, [COLUMN_NAME])


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            'This migration inspects the database to find the dynamically '
            'named cl_table_* listing tables, so --sql/offline mode is not '
            'supported.'
        )

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for table in _listing_tables(inspector):
        if COLUMN_NAME not in _column_names(inspector, table):
            continue

        index_names = {index['name'] for index in inspector.get_indexes(table)}
        if _index_name(table) in index_names:
            op.drop_index(_index_name(table), table_name=table)

        op.drop_column(table, COLUMN_NAME)
