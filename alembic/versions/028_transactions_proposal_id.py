"""Which proposal created a record

Revision ID: 1a0da0407b1e
Revises: 0ad20b703fe9
Create Date: 2026-12-05

Records on a shared account say "Proposed by X, approved by Y". The approver is created_by_user_id;
this column holds the proposal that created the row, so the proposer is one join away.

Additive: one nullable uuid column, no foreign key (a proposal can be deleted or expire without
touching the record) and no index (Records looks up at most one page of ids). This migration reads
and changes no row, so it needs no arming flag and is safe on every container start; a rerun
adds nothing because of IF NOT EXISTS.

The t.* views (transactions_idr, cashflow_transactions) are dropped and recreated with 020's SQL
so they carry the new column, as 026 did; date_helpers is not touched.

downgrade(): drops both views, drops the column, recreates both views.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "1a0da0407b1e"
down_revision: Union[str, None] = "0ad20b703fe9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TRANSACTIONS_IDR = """
CREATE VIEW transactions_idr AS
SELECT t.*,
       CASE WHEN t.currency = 'IDR' THEN t.amount ELSE t.amount * r.rate END AS amount_idr,
       CASE WHEN t.currency = 'IDR' THEN 1 ELSE r.rate END AS fx_rate,
       CASE WHEN t.currency = 'IDR' THEN NULL
            ELSE COALESCE(r.rate_effective_date, r.rate_date) END AS fx_rate_date
FROM transactions t
LEFT JOIN LATERAL (
    SELECT c.rate, c.rate_date, c.rate_effective_date
    FROM fx_rate_cache c
    WHERE t.currency = 'USD'
      AND c.base_currency = 'USD' AND c.quote_currency = 'IDR'
      AND c.rate_date BETWEEN t.date::date - 7 AND t.date::date
    ORDER BY c.rate_date DESC
    LIMIT 1
) r ON true
"""

_CASHFLOW = (
    "CREATE VIEW cashflow_transactions AS SELECT t.* FROM transactions_idr t "
    "WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.id = t.account_id AND a.type = 'investment')"
)


def upgrade() -> None:
    op.execute("DROP VIEW IF EXISTS cashflow_transactions")
    op.execute("DROP VIEW IF EXISTS transactions_idr")
    op.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS proposal_id uuid")
    op.execute(_TRANSACTIONS_IDR)
    op.execute(_CASHFLOW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS cashflow_transactions")
    op.execute("DROP VIEW IF EXISTS transactions_idr")
    op.execute("ALTER TABLE transactions DROP COLUMN IF EXISTS proposal_id")
    op.execute(_TRANSACTIONS_IDR)
    op.execute(_CASHFLOW)
