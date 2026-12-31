"""Wallet CSV parsing (importer.parse_csv). Account and currency rules on insert are covered in
test_currency_enforcement.py and test_sharing.py. Synthetic values only."""

from datetime import datetime

import pytest

from backend.importer import parse_csv

# The full header of a Wallet export.
HEADER = (
    "account;category;currency;amount;ref_currency_amount;type;payment_type;payment_type_local;note;date;"
    "gps_latitude;gps_longitude;gps_accuracy_in_meters;warranty_in_month;transfer;payee;labels;envelope_id;"
    "custom_category"
)


def _row(currency="IDR", amount="-50000.00", note="lunch", date="2024-04-01 12:00:00", transfer="false", payee=""):
    return (f"Cash;Food;{currency};{amount};{amount};Expenses;TRANSFER;Bank transfer;{note};{date};"
            f";;;0;{transfer};{payee};;1001;false")


def _parse(*rows):
    return parse_csv("\n".join((HEADER, *rows)) + "\n")


def test_expense_row_maps_every_field():
    assert _parse(_row()) == ([{
        "account": "Cash", "date": datetime(2024, 4, 1, 12), "amount": -50000.0, "currency": "IDR",
        "category": "Food", "raw_category": "Food", "merchant": "lunch", "notes": "lunch", "is_transfer": False,
    }], 0, "IDR")


def test_payee_preferred_over_note_as_merchant():
    row = _parse(_row(payee="Example Diner", note="fast food"))[0][0]
    assert (row["merchant"], row["notes"]) == ("Example Diner", "fast food")


@pytest.mark.parametrize("value, expected", [("true", True), ("TRUE", True), ("false", False)])
def test_transfer_flag(value, expected):
    assert _parse(_row(transfer=value))[0][0]["is_transfer"] is expected


def test_other_currency_and_bad_amount_rows_are_skipped_and_counted():
    rows, skipped, currency = _parse(_row(), _row(currency="USD", amount="-10.00"), _row(amount="abc"), _row())
    assert (len(rows), skipped, currency) == (2, 2, "IDR")


@pytest.mark.parametrize("amount", ["nan", "inf", "-Infinity", "1e999"])
def test_non_finite_amount_is_skipped(amount):
    rows, skipped, _ = _parse(_row(amount=amount), _row())
    assert (len(rows), skipped) == (1, 1)


def test_comma_delimiter_and_date_only():
    rows, _, _ = parse_csv("account,category,currency,amount,type,note,date,transfer\n"
                           "Cash,Food,IDR,-1000,Expenses,x,2024-04-01,false\n")
    assert rows[0]["date"] == datetime(2024, 4, 1)


def test_unrecognized_date_raises():
    with pytest.raises(ValueError, match="Unrecognized date"):
        _parse(_row(date="01/04/2024"))


def test_header_only_returns_no_rows():
    assert _parse() == ([], 0, "")


def test_empty_file_raises():
    with pytest.raises(ValueError, match="empty"):
        parse_csv("")


def test_missing_column_is_named_in_a_422(authed):
    body = "account;category;currency;amount;type;note;date\nCash;Food;IDR;-1000;Expenses;x;2024-01-01\n"
    resp = authed.post("/import", files={"file": ("x.csv", body.encode(), "text/csv")})
    assert resp.status_code == 422
    assert "Missing required columns ['transfer']" in resp.json()["detail"]
