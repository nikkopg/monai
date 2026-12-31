"""
Wallet by BudgetBakers CSV import.

Parses the semicolon-delimited Wallet export, validates required columns, enforces a
single primary currency, and bulk-inserts into Postgres via SQLAlchemy.

Rows go only into accounts the importer owns, found by exact name; an unknown name creates
an owned IDR account. A name that matches an account shared with the importer (any letter
case) refuses the whole file before anything is written (D-23).
"""

import csv
import logging
import math
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend import scope
from backend.models import Account, Transaction

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = {
    "account", "category", "currency", "amount", "type", "note", "date", "transfer",
}

_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


def _detect_delimiter(first_line: str) -> str:
    for delim in (";", ",", "\t"):
        if delim in first_line:
            return delim
    return ";"


def _parse_date(value: str) -> datetime:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: {value!r}")


def parse_csv(text_content: str, primary_currency: str | None = None) -> tuple[list[dict], int, str]:
    """
    Parse Wallet CSV text into normalized transaction dicts.

    Returns (rows, skipped_count, detected_primary_currency).
    Raises ValueError on missing required columns.
    """
    lines = text_content.splitlines(keepends=True)
    if not lines:
        raise ValueError("CSV is empty")

    delimiter = _detect_delimiter(lines[0])
    reader = csv.DictReader(lines, delimiter=delimiter)

    if reader.fieldnames is None:
        raise ValueError("Could not read CSV header")

    actual = {c.strip().lower() for c in reader.fieldnames}
    missing = REQUIRED_COLUMNS - actual
    if missing:
        raise ValueError(
            f"Missing required columns {sorted(missing)}\n"
            f"  expected: {sorted(REQUIRED_COLUMNS)}\n"
            f"  found:    {sorted(actual)}"
        )

    rows: list[dict] = []
    skipped = 0
    detected = primary_currency

    for raw in reader:
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        currency = row["currency"]

        if detected is None:
            detected = currency

        if currency != detected:
            logger.warning("Skip row (currency %s != %s): %s", currency, detected, row.get("note", ""))
            skipped += 1
            continue

        try:
            amount = float(row["amount"])
            if not math.isfinite(amount):  # float() accepts "nan" and "inf"
                raise ValueError
        except ValueError:
            logger.warning("Skip row, bad amount: %r", row["amount"])
            skipped += 1
            continue

        payee = row.get("payee", "").strip()
        note = row.get("note", "").strip()

        rows.append({
            "account": row["account"],
            "date": _parse_date(row["date"]),
            "amount": amount,
            "currency": currency,
            "category": row["category"],
            "raw_category": row["category"],
            "merchant": payee if payee else note,
            "notes": note,
            "is_transfer": row["transfer"].strip().lower() == "true",
        })

    return rows, skipped, (detected or "")


def _get_or_create_account(db: Session, name: str) -> Account:
    acc = scope.resolve_writable_account(db, name)
    if acc is None:
        from backend.writes import _refuse_taken_account_name  # lazy: writes imports this module

        _refuse_taken_account_name(db, name)  # D-11: no second account differing only in case
        # Auto-created accounts are always IDR; a USD account only comes from the account manager (Phase 44).
        acc = Account(name=name, currency="IDR")
        db.add(acc)
        db.flush()  # assign id
    return acc


def _load_category_id_map(db: Session) -> tuple[dict[str, int], int]:
    """One SELECT over categories -> exact name->id map (D-08 dual-write) plus
    the Uncategorized system row's id as the fallback for unmapped/unknown
    imported strings (D-04). Multiple categories can share a name across the
    hierarchy (different parents) — the map keeps whichever id `dict()`
    resolves last, which is deterministic (rows are ordered by id) but not
    meaningful; imported strings match hierarchy node names 1:1 for
    everything migration 009 created, so real ambiguity here is not expected.
    """
    rows = db.execute(text("SELECT name, id FROM categories ORDER BY id")).fetchall()
    name_to_id = {name: cid for name, cid in rows}
    uncategorized = db.execute(
        text("SELECT id FROM categories WHERE name = 'Uncategorized' AND is_system = true LIMIT 1")
    ).first()
    if uncategorized is None:
        raise ValueError("Uncategorized system category not found — check migration 009 seeding")
    return name_to_id, uncategorized[0]


def _owned_by_name(db: Session, rows: list[dict]) -> dict[str, Account]:
    """The importer's owned accounts by exact name (unique per owner). Raises ValueError when a file
    names a shared account, the first in alphabetical order so the message is stable."""
    names = {r["account"] for r in rows}
    if not names:
        return {}
    owned = {a.name: a for a in db.query(Account).filter(Account.id.in_(scope.owned_account_ids()))}
    shared = {a.name.lower() for a in db.query(Account).filter(
        Account.id.in_(scope.visible_account_ids()), Account.id.not_in(scope.owned_account_ids()))}
    from backend.writes import _refuse_taken_account_name  # lazy: writes imports this module

    new: dict[str, str] = {}
    for name in sorted(names - owned.keys()):
        if name.lower() in shared:
            raise ValueError(f"'{name}' is shared with you, and imports can only go into your own accounts. "
                             "Change that account name in the file")
        _refuse_taken_account_name(db, name)  # D-11: an owned account differing only in case
        if (other := new.setdefault(name.lower(), name)) != name:
            raise ValueError(f"The file names one account two ways, '{other}' and '{name}'. Use one spelling")
    return owned


def insert_rows(db: Session, rows: list[dict]) -> tuple[int, int]:
    """Insert rows; returns (inserted, skipped). A row whose currency differs from
    its account's (IDR for an account that does not exist yet) is skipped and
    counted, never inserted and never given a new account (D-07)."""
    name_to_id, uncategorized_id = _load_category_id_map(db)
    accounts = _owned_by_name(db, rows)  # refuses a shared name before the first write
    inserted = skipped = 0
    mismatches: dict[tuple[str, str, str], int] = {}  # (account, row currency, account currency) -> rows
    for r in rows:
        acc = accounts.get(r["account"])
        target = acc.currency if acc is not None else "IDR"
        row_cur = (r["currency"] or "").strip().upper()
        if row_cur != target:
            key = (r["account"], row_cur, target)
            mismatches[key] = mismatches.get(key, 0) + 1
            skipped += 1
            continue
        if acc is None:
            # Auto-created accounts are always IDR; a USD account only comes from the account manager (Phase 44).
            acc = accounts[r["account"]] = Account(name=r["account"], currency="IDR")
            db.add(acc)
            db.flush()  # assign id; the owner is stamped from the acting user
        db.add(Transaction(
            date=r["date"],
            amount=r["amount"],
            currency=acc.currency,
            category=r["category"],
            raw_category=r["raw_category"],
            category_id=name_to_id.get(r["category"], uncategorized_id),  # D-08 dual-write
            merchant=r["merchant"],
            notes=r["notes"],
            account_id=acc.id,
            is_transfer=r["is_transfer"],
        ))
        inserted += 1
    for (account, row_cur, target), n in mismatches.items():  # one line per pair, not per row
        logger.warning("Skipped %d row(s) for account %r (currency %s != account currency %s)", n, account, row_cur, target)
    db.commit()
    return inserted, skipped


def import_csv_text(db: Session, text_content: str) -> tuple[int, int, int, str]:
    """Parse + insert. Returns (parsed, inserted, skipped, currency); rows whose
    currency differs from their account's are counted in skipped."""
    rows, skipped, currency = parse_csv(text_content)
    inserted, mismatched = insert_rows(db, rows)
    return len(rows), inserted, skipped + mismatched, currency
