"""Batch trade proposals: MCP propose_trades and chat propose_add_trades, one shared validator.

Synthetic values only (ZZ45 accounts, zz45- platforms, 1996 dates), on monai_test.
"""
import uuid
from decimal import Decimal

import pytest
from fastmcp.exceptions import ToolError

from backend import mcp_writes
from backend.schemas import TradeRow
from backend.tests.test_cross_currency_moves import zz45  # noqa: F401 — fixture


@pytest.fixture()
def world(zz45):  # noqa: F811
    from backend.models import Platform
    acct, pid = zz45.account("cash"), zz45.platform()

    class W:
        z, db, account, platform_id = zz45, zz45.db, acct, pid
        platform = zz45.db.get(Platform, pid).name

        def row(self, day, side, qty, price=100, **kw):
            return {"date": f"1996-03-{day:02d}", "side": side, "platform": self.platform, "ticker": "ZZ45T",
                    "quantity": qty, "price": price, "account": self.account, "cash_amount": qty * price, **kw}

        def propose(self, *rows, **kw):
            res = mcp_writes.propose_trades([TradeRow(**r) for r in rows], **kw)
            zz45.proposal_ids.append(uuid.UUID(res["proposal_id"]))
            return res, self.load(res)

        def load(self, res):
            from backend.models import Proposal
            self.db.expire_all()
            return self.db.get(Proposal, uuid.UUID(res["proposal_id"]))

        def holding(self, ticker="ZZ45T"):
            from backend.models import Holding
            self.db.expire_all()
            return self.db.query(Holding).filter_by(platform_id=pid, ticker=ticker).one_or_none()

        def hold(self, qty):
            from backend.models import Holding
            self.db.add(Holding(ticker="ZZ45T", quantity=qty, avg_cost=100, currency="IDR", platform_id=pid))
            self.db.commit()

    return W()


def test_newest_first_history_is_applied_oldest_first(world):
    """A same-day buy then sell listed newest first only works if the order is turned around."""
    res, p = world.propose(world.row(9, "buy", 1), world.row(5, "sell", 4), world.row(5, "buy", 10))
    assert [(r["after"]["date"][-2:], r["after"]["side"]) for r in p.payload["rows"]] == [
        ("05", "buy"), ("05", "sell"), ("09", "buy")]
    assert p.operation == "add_trades" and p.channel == "mcp"
    assert res["positions"] == [{"platform": world.platform, "ticker": "ZZ45T", "before": "0", "after": "7"}]
    assert world.z.tx_rows(world.account) == [] and world.holding() is None  # nothing written yet
    done = mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    assert done["message"] == "Applied: recorded 3 trades (0 skipped)"
    assert world.holding().quantity == Decimal(7)
    txs = world.z.tx_rows(world.account)
    assert [t.amount for t in txs] == [Decimal(-1000), Decimal(400), Decimal(-100)]
    assert all(t.is_transfer for t in txs)


def test_full_sell_closes_the_position_and_a_later_buy_reopens_it(world):
    from backend.models import ClosedPosition
    res, p = world.propose(world.row(1, "buy", 5), world.row(2, "sell", 5, 120), world.row(3, "buy", 2))
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    assert world.holding().quantity == Decimal(2)
    closed = world.db.query(ClosedPosition).filter_by(platform_id=world.platform_id).all()
    assert [c.realized_pnl for c in closed] == [Decimal(100)]
    for c in closed:
        world.db.delete(c)
    world.db.commit()


@pytest.mark.parametrize("bad, words", [
    ({"platform": "zz45-nosuch"}, "unknown platform"),
    ({"account": "ZZ45 nosuch"}, "unknown account"),
    ({"quantity": 0}, "quantity must be"),
    ({"price": "nan"}, "price must be"),
    ({"cash_amount": "0.001"}, "cash_amount must be"),
    ({"date": "2999-01-01"}, "future"),
    ({"fee": 1}, "fee must be"),
    ({"fee": 9, "fee_kind": "coin"}, "coin fee"),
    ({"price_currency": "USD"}, "one currency per position"),
])
def test_one_bad_row_refuses_the_batch(world, bad, words):
    from backend.models import Proposal
    before = world.db.query(Proposal).count()
    with pytest.raises(ToolError, match=words) as e:
        mcp_writes.propose_trades([TradeRow(**world.row(1, "buy", 1)), TradeRow(**world.row(2, "buy", 1, **bad))])
    assert "row 1:" in str(e.value) and "row 0:" not in str(e.value)
    assert world.db.query(Proposal).count() == before


def test_limits(world):
    for rows, words in (([], "at least one"), ([TradeRow(**world.row(1, "buy", 1))] * 201, "Too many trades")):
        with pytest.raises(ToolError, match=words):
            mcp_writes.propose_trades(rows)


def test_oversell_is_refused_and_names_the_row_as_sent(world):
    with pytest.raises(ToolError, match="row 0: sells more"):
        mcp_writes.propose_trades([TradeRow(**world.row(8, "sell", 3)), TradeRow(**world.row(7, "buy", 2))])


def test_coin_fee_counts_against_what_can_be_sold(world):
    buy = world.row(1, "buy", 2, fee="0.5", fee_kind="coin")
    with pytest.raises(ToolError, match="row 1: sells more"):
        mcp_writes.propose_trades([TradeRow(**buy), TradeRow(**world.row(2, "sell", 2))])
    res, p = world.propose(buy, world.row(2, "sell", 1))
    assert res["positions"][0]["after"] == "0.5"
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    assert world.holding().quantity == Decimal("0.5")  # the preview matches what was written


def test_existing_holding_is_reported_and_ticker_spelling_reused(world):
    world.hold(10)
    res, p = world.propose(world.row(1, "buy", 2, ticker="zz45t"), world.row(2, "sell", 11))
    assert res["positions"][0] | {"platform": ""} == {"platform": "", "ticker": "ZZ45T", "before": "10", "after": "1"}
    assert {r["after"]["ticker"] for r in p.payload["rows"]} == {"ZZ45T"}
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    assert world.holding().quantity == Decimal(1)


def test_sending_the_same_history_again_is_flagged(world):
    res, p = world.propose(world.row(1, "buy", 3))
    assert res["duplicates"] == []
    mcp_writes.confirm_proposal(res["proposal_id"], p.code)
    again, p2 = world.propose(world.row(1, "buy", 3), world.row(20, "buy", 7))
    assert [d["row"] for d in again["duplicates"]] == [0]
    assert again["duplicates"][0]["matches"][0]["kind"] == "transaction"
    assert [r.get("possible_duplicate") for r in p2.payload["rows"]] == [True, None]


def test_replace_and_reject(world):
    _, p1 = world.propose(world.row(1, "buy", 3))
    res, _ = world.propose(world.row(1, "buy", 4), replaces=str(p1.id))
    world.db.expire_all()
    assert p1.status == "superseded" and res["duplicates"] == []
    assert mcp_writes.reject_proposal(res["proposal_id"])["status"] == "rejected"
    world.load(res).supersedes_id = None  # so teardown can delete the pair in any order
    world.db.commit()


def test_skipped_row_is_not_applied_and_has_no_category(world, client, approver_key, signed_in):
    res, p = world.propose(world.row(1, "buy", 3), world.row(10, "buy", 4))
    hdr = {"MONAI_APPROVER_KEY": approver_key}
    url = f"/proposals/{res['proposal_id']}"
    assert client.patch(f"{url}/rows/0", json={"category": None}, headers=hdr).status_code == 422
    assert client.patch(f"{url}/rows/0", json={"skip": True}, headers=hdr).status_code == 200
    assert client.post(f"{url}/approve", headers=hdr).status_code == 200
    assert world.holding().quantity == Decimal(4)
    assert len(world.z.tx_rows(world.account)) == 1


def test_a_failure_while_applying_writes_nothing(world, client, approver_key, signed_in):
    """Skipping the buy a later sell needs is only caught on approval; the whole batch rolls back."""
    res, _ = world.propose(world.row(1, "buy", 1), world.row(2, "buy", 3), world.row(3, "sell", 4))
    hdr, url = {"MONAI_APPROVER_KEY": approver_key}, f"/proposals/{res['proposal_id']}"
    client.patch(f"{url}/rows/0", json={"skip": True}, headers=hdr)
    r = client.post(f"{url}/approve", headers=hdr)
    assert r.status_code == 422 and "exceeds" in r.json()["detail"]
    assert world.holding() is None and world.z.tx_rows(world.account) == []
    assert world.load(res).status == "pending"


def test_chat_tool_takes_plain_dicts_and_confirms_with_its_token(world, client, api_key):
    from backend.tools import TOOLS
    res = TOOLS["propose_add_trades"](rows=[world.row(1, "buy", 3), world.row(2, "sell", 1)])
    world.z.proposal_ids.append(uuid.UUID(res["proposal_id"]))
    p = world.load(res)
    assert p.channel == "chat" and p.code is None and "next_step" not in res
    r = client.post(f"/proposals/{p.id}/confirm", json={"token": p.token}, headers={"MONAI_API_KEY": api_key})
    assert r.status_code == 200, r.text
    assert world.holding().quantity == Decimal(2)
    bad = TOOLS["propose_add_trades"](rows=[{"side": "hold"}, "junk"])
    assert "row 0:" in bad["error"] and "side" in bad["error"] and "row 1:" in bad["error"]
