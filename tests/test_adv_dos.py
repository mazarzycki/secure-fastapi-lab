import re
import time

import pytest
from pydantic import BaseModel, Field, ValidationError

from app.advanced.dos import keyset_page
from app.db import SessionLocal


def test_backtracking_regex_vs_pydantic_engine():
    evil = re.compile(r"^(a+)+$")                       # nested quantifier: catastrophic backtracking
    t = time.perf_counter()
    evil.match("a" * 22 + "!")
    slow = time.perf_counter() - t

    class Model(BaseModel):
        value: str = Field(pattern=r"^(a+)+$")           # Pydantic uses a linear-time engine

    t = time.perf_counter()
    with pytest.raises(ValidationError):
        Model(value="a" * 10_000 + "!")
    fast = time.perf_counter() - t
    assert fast < slow


async def test_keyset_pagination(client, users):
    async with SessionLocal() as s:
        first = await keyset_page(s, None, limit=2)
        assert [p.id for p in first["items"]] == [3, 2] and first["next_after_id"] == 2
        second = await keyset_page(s, first["next_after_id"], limit=2)
        assert [p.id for p in second["items"]] == [1] and second["next_after_id"] is None
