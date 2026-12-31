"""Shared seed and cleanup helpers for the tests that write accounts, platforms and holdings.

`_holder_account` is an autouse fixture: importing it into a test module turns it on there.
"""
import pytest
from sqlalchemy import text


@pytest.fixture(scope="module", autouse=True)
def _holder_account():
    """An account the admin owns, for the records these tests seed: a record belongs to a visible
    account (49-03), so one with no account answers 404. Removed with its records after the module."""
    from backend.db import engine

    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES "
            "('zz49 holder', 'liquid', 'IDR', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1))"))
    yield
    with engine.begin() as c:
        c.execute(text("DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE name = 'zz49 holder')"))
        c.execute(text("DELETE FROM accounts WHERE name = 'zz49 holder'"))


def _holder_id(db) -> int:
    return db.execute(text("SELECT id FROM accounts WHERE name = 'zz49 holder'")).scalar_one()


def _make_account(db, name: str, currency: str = "IDR", type: str = "liquid") -> int:
    """Insert an account, replacing a leftover of the same name from a prior run; return its id."""
    from backend.models import Account
    existing = db.query(Account).filter(Account.name == name).first()
    if existing:
        db.delete(existing)
        db.commit()
    acc = Account(name=name, type=type, currency=currency)
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc.id


def _cleanup_account(db, name: str) -> None:
    """Remove an account and every dependent transaction/audit-log row."""
    from backend.models import Account, AuditLog, Transaction
    acc = db.query(Account).filter(Account.name == name).first()
    if acc is None:
        return
    tx_ids = [t.id for t in db.query(Transaction).filter(Transaction.account_id == acc.id).all()]
    if tx_ids:
        db.query(AuditLog).filter(
            AuditLog.entity == "transaction", AuditLog.entity_id.in_(tx_ids)
        ).delete(synchronize_session=False)
        db.query(Transaction).filter(Transaction.id.in_(tx_ids)).delete(synchronize_session=False)
    db.query(AuditLog).filter(AuditLog.entity == "account", AuditLog.entity_id == acc.id).delete()
    db.delete(acc)
    db.commit()


def _make_platform(db, name: str, kind: str = "brokerage") -> int:
    """Insert a platform, replacing a leftover of the same name from a prior run; return its id."""
    from backend.models import Platform
    existing = db.query(Platform).filter(Platform.name == name).first()
    if existing:
        db.delete(existing)
        db.commit()
    plat = Platform(name=name, kind=kind)
    db.add(plat)
    db.commit()
    db.refresh(plat)
    return plat.id


def _cleanup_platform(db, platform_id: int) -> None:
    from backend.models import Platform
    plat = db.get(Platform, platform_id)
    if plat is not None:
        db.delete(plat)
        db.commit()


def _cleanup_ticker(db, ticker: str) -> None:
    """Remove any holding/events/price_cache/audit rows for a ticker."""
    from backend.models import AuditLog, Holding, PortfolioEvent, PriceCache
    hids = [h.id for h in db.query(Holding).filter(Holding.ticker == ticker).all()]
    if hids:
        db.query(AuditLog).filter(
            AuditLog.entity == "holding", AuditLog.entity_id.in_(hids)
        ).delete(synchronize_session=False)
    eids = [e.id for e in db.query(PortfolioEvent).filter(PortfolioEvent.ticker == ticker).all()]
    if eids:
        db.query(AuditLog).filter(
            AuditLog.entity == "portfolio_event", AuditLog.entity_id.in_(eids)
        ).delete(synchronize_session=False)
    db.query(PortfolioEvent).filter(PortfolioEvent.ticker == ticker).delete(synchronize_session=False)
    db.query(Holding).filter(Holding.ticker == ticker).delete(synchronize_session=False)
    db.query(PriceCache).filter(PriceCache.ticker == ticker).delete(synchronize_session=False)
    db.commit()
