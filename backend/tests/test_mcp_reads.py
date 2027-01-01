"""MCP-only reads and propose_transaction_edits. Synthetic ZZ45 data on monai_test."""
import uuid

import pytest
from fastmcp.exceptions import ToolError

from backend import mcp_reads, mcp_writes, scope
from backend.mcp_writes import TxnEdit
from backend.schemas import TradeRow
from backend.tests.test_cross_currency_moves import zz45  # noqa: F401 — fixture
from backend.tests.test_trade_batch import world  # noqa: F401 — fixture
from backend.tests.leak_fixture import write_world  # noqa: F401 — fixture
from backend.writes import apply_add_transaction


@pytest.fixture()
def spend(world):  # noqa: F811
    """Two expenses on the world's account; returns their ids, oldest first."""
    ids = [apply_add_transaction(world.db, {"account": world.account, "amount": a, "date": d, "merchant": "ZZ Shop",
                                            "category": None}).id for a, d in ((-100, "1996-03-01"), (-200, "1996-03-02"))]
    world.db.commit()
    return ids


def _edit(world, *rows, **kw):  # noqa: F811
    res = mcp_writes.propose_transaction_edits([TxnEdit(**r) for r in rows], **kw)
    world.z.proposal_ids.append(uuid.UUID(res["proposal_id"]))
    return res, world.load(res)


def test_list_trades_filters_pages_and_shows_closed(world):  # noqa: F811
    from backend.models import ClosedPosition
    res, p = world.propose(world.row(1, "buy", 5), world.row(2, "sell", 5), world.row(3, "buy", 2), world.row(4, "buy", 1))
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    out = mcp_reads.list_trades(platform=world.platform.upper(), limit=1)
    assert out["total"] == 2 and [(r["date"], r["quantity"], r["cash_amount"]) for r in out["rows"]] == [
        ("1996-03-04", "1", "100")]
    assert [c["close_date"] for c in out["closed_positions"]] == ["1996-03-02"]
    assert mcp_reads.list_trades(platform=world.platform, ticker="zz45t", end_date="1996-03-03")["total"] == 1
    world.db.query(ClosedPosition).filter_by(platform_id=world.platform_id).delete()
    world.db.commit()
    for bad in ({"platform": "zz45-nosuch"}, {"start_date": "March"}):
        with pytest.raises(ToolError):
            mcp_reads.list_trades(**bad)


def test_search_ledger_sees_trade_cash_and_pages(world, spend):  # noqa: F811
    res, p = world.propose(world.row(5, "buy", 3))
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    first = mcp_reads.search_ledger(account=world.account, limit=2)
    assert [(r["amount"], r["trade_kind"]) for r in first["rows"]] == [("-300", "buy"), ("-200", None)]
    rest = mcp_reads.search_ledger(account=world.account, limit=2, offset=first["next_offset"])
    assert [r["id"] for r in rest["rows"]] == [spend[0]] and rest["next_offset"] is None
    assert [r["id"] for r in mcp_reads.search_ledger(account=world.account, text="zz shop", amount_min=150)["rows"]] == [spend[1]]
    with pytest.raises(ToolError):
        mcp_reads.search_ledger(account="ZZ45 nosuch")


def test_list_proposals_reports_status_without_secrets(world):  # noqa: F811
    res, p = world.propose(world.row(1, "buy", 1))
    one = mcp_reads.list_proposals(proposal_id=res["proposal_id"])
    assert one["rows"][0]["status"] == "pending" and p.code not in str(one) and p.token not in str(one)
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    assert mcp_reads.list_proposals(proposal_id=res["proposal_id"])["rows"][0]["status"] == "confirmed"
    with pytest.raises(ToolError):
        mcp_reads.list_proposals(proposal_id=str(uuid.uuid4()))


def test_reads_are_scoped_to_the_caller(write_world):
    w = write_world
    a, b = w.accts["A_priv"].name, w.uid["B"]
    with scope.as_user(w.uid["A"]):
        assert mcp_reads.search_ledger(account=a)["rows"]
        plat = mcp_reads.list_trades()["rows"][0]["platform"]
    with scope.as_user(b):
        assert plat not in {r["platform"] for r in mcp_reads.list_trades()["rows"]}
        trade = TradeRow(date="1996-03-01", side="buy", platform=plat, ticker="ZZ", quantity=1, price=1,
                         account=w.accts["B_priv"].name, cash_amount=1)
        for call in (lambda: mcp_reads.search_ledger(account=a), lambda: mcp_reads.list_trades(platform=plat),
                     lambda: mcp_writes.propose_trades([trade])):
            with pytest.raises(ToolError):
                call()


def test_edits_change_only_what_was_sent(world, spend):  # noqa: F811
    from backend.models import Transaction
    other = world.z.account("other")
    res, p = _edit(world, {"id": spend[0], "merchant": "ZZ New"}, {"id": spend[1], "account": other, "amount": -250})
    assert p.payload["rows"][0]["after"] == {"merchant": "ZZ New"}
    world.db.get(Transaction, spend[0]).notes = "newer note"  # edited in monai while the proposal waits
    world.db.commit()
    assert mcp_writes.confirm_proposal(res["proposal_id"], p.code)["message"] == "Applied: edited 2 transactions"
    world.db.expire_all()
    t0, t1 = (world.db.get(Transaction, i) for i in spend)
    assert (t0.merchant, t0.notes, t0.amount) == ("ZZ New", "newer note", -100)
    assert (t1.account.name, t1.amount, t1.merchant) == (other, -250, "ZZ Shop")


def test_edits_refuse_bad_rows_and_trade_legs(world, spend):  # noqa: F811
    res, p = world.propose(world.row(5, "buy", 3))
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    leg = mcp_reads.search_ledger(account=world.account, limit=1)["rows"][0]["id"]
    usd = world.z.account("usd", "USD")
    for bad, words in (({"id": leg, "notes": "x"}, "part of a transfer"), ({"id": 2**31 - 1, "notes": "x"}, "no transaction"),
                       ({"id": spend[0]}, "nothing to change"), ({"id": spend[0], "category": "ZZ nosuch"}, "unknown category"),
                       ({"id": spend[0], "amount": 0}, "amount must"), ({"id": spend[0], "account": usd}, "another currency")):
        with pytest.raises(ToolError, match=words):
            mcp_writes.propose_transaction_edits([TxnEdit(**bad)])
    with pytest.raises(ToolError, match="only once"):
        mcp_writes.propose_transaction_edits([TxnEdit(id=spend[0], notes="a")] * 2)


def test_edits_can_be_replaced_and_rejected(world, spend):  # noqa: F811
    _, p1 = _edit(world, {"id": spend[0], "notes": "a"})
    res, p2 = _edit(world, {"id": spend[0], "notes": "b"}, replaces=str(p1.id))
    world.db.expire_all()
    assert p1.status == "superseded"
    assert mcp_writes.reject_proposal(res["proposal_id"])["status"] == "rejected"
    world.load(res).supersedes_id = None
    world.db.commit()


def test_idr_holding_with_trades_refuses_a_direct_quantity_edit(world):  # noqa: F811
    from backend.writes import apply_edit_holding
    res, p = world.propose(world.row(1, "buy", 5))
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    h = world.holding()
    with pytest.raises(ValueError, match="come from its trades"):
        apply_edit_holding(world.db, h.id, {"quantity": 9}, None)
    apply_edit_holding(world.db, h.id, {"quantity": 5.0, "asset_type": "other"}, None)  # unchanged numbers pass
    world.db.rollback()


def test_chat_refuses_an_unknown_category_and_balances_take_no_dates(world, spend):  # noqa: F811
    from backend.tools import TOOLS
    assert "list_categories" in TOOLS["propose_add_transaction"]("1996-03-01", -1, world.account, "ZZ nosuch")["error"]
    assert "list_categories" in TOOLS["propose_edit_transaction"](spend[0], category="ZZ nosuch")["error"]
    with pytest.raises(TypeError):
        TOOLS["account_balances"](period_start="1996-03-01")
