"""A trade saved without a date is dated today in Jakarta, not in UTC."""

from datetime import date, datetime, timezone

from backend import fx, writes


def test_undated_trade_uses_the_jakarta_date(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(1995, 6, 30, 22, 0, tzinfo=timezone.utc).astimezone(tz)  # 05:00 on 1 July in Jakarta

    monkeypatch.setattr(fx, "datetime", Clock)
    monkeypatch.setattr(writes, "datetime", Clock)
    assert writes._event_date({}) == date(1995, 7, 1)
    assert writes._event_date({"date": "1995-01-02"}) == date(1995, 1, 2)
