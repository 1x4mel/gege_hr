"""Bench-free tests for ``utils/naming.py::_next_sequence``.

Regression for 07/12/2026: the .116 reboot reset the (non-persistent) Redis
counter mid-day, so ``set_yymmdd_name`` handed out ``MC-261207-000001…`` again
and mobile check-ins failed with "already exists" until the counter passed
the morning's names.
"""

from __future__ import annotations

import importlib
import re
import sys
import types

import pytest


class _FakeRedis:
    def __init__(self, fail=False):
        self.store = {}
        self.fail = fail

    def incr(self, key):
        if self.fail:
            raise ConnectionError("redis down")
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    def incrby(self, key, amount):
        self.store[key] = self.store.get(key, 0) + amount
        return self.store[key]


class _FakeDB:
    def __init__(self, names):
        self.names = names  # doctype -> list of names

    def sql(self, query, values):
        table = re.search(r"`tab(.+?)`", query).group(1)
        prefix = values[0].rstrip("%")
        hits = [n for n in self.names.get(table, []) if n.startswith(prefix)]
        return ((max(hits) if hits else None,),)


@pytest.fixture
def naming(monkeypatch):
    def _load(names, redis):
        stub = types.ModuleType("frappe")
        stub.db = _FakeDB(names)
        stub.cache = lambda: redis
        monkeypatch.setitem(sys.modules, "frappe", stub)
        import gege_hr.gege_hr.utils.naming as mod

        return importlib.reload(mod)

    return _load


MC = "VN Mobile Checkin Attempt"


def test_fresh_day_starts_at_one(naming):
    mod = naming({MC: ["MC-261206-000050"]}, _FakeRedis())
    assert mod._next_sequence("MC", "261207") == 1
    assert mod._next_sequence("MC", "261207") == 2


def test_counter_reset_midday_jumps_past_db(naming):
    used = [f"MC-261207-{i:06d}" for i in range(1, 24)]
    redis = _FakeRedis()  # empty = Redis restarted after these were created
    mod = naming({MC: used}, redis)
    assert mod._next_sequence("MC", "261207") == 24
    assert mod._next_sequence("MC", "261207") == 25
    assert redis.store["gege_hr:seq:MC:261207"] == 25


def test_counter_ahead_of_db_is_kept(naming):
    redis = _FakeRedis()
    redis.store["gege_hr:seq:MC:261207"] = 40
    mod = naming({MC: ["MC-261207-000010"]}, redis)
    assert mod._next_sequence("MC", "261207") == 41


def test_redis_down_uses_db_max(naming):
    mod = naming({MC: ["MC-261207-000007", "MC-261207-000003"]}, _FakeRedis(fail=True))
    assert mod._next_sequence("MC", "261207") == 8


def test_set_yymmdd_name_after_reset(naming, monkeypatch):
    from datetime import datetime as real_dt

    used = [f"MC-261207-{i:06d}" for i in range(1, 8)]
    mod = naming({MC: used}, _FakeRedis())

    class _DT:
        @staticmethod
        def utcnow():
            return real_dt(2026, 12, 7, 10, 5)

    monkeypatch.setattr(mod, "datetime", _DT)
    doc = types.SimpleNamespace(doctype=MC, name=None)
    mod.set_yymmdd_name(doc)
    assert doc.name == "MC-261207-000008"
