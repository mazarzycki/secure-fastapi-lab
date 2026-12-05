from sqlalchemy import bindparam, select, text

from app.db import SessionLocal
from app.models import Product


async def vulnerable_search(session, q: str):
    # DON'T: user input pasted into SQL text
    sql = text(f"SELECT id, name FROM product WHERE name LIKE '%{q}%'")
    return (await session.execute(sql)).all()


async def safe_search_text(session, q: str):
    # DO: raw SQL is fine when the value is a bound parameter
    sql = text("SELECT id, name FROM product WHERE name LIKE :pattern")
    return (await session.execute(sql, {"pattern": f"%{q}%"})).all()


async def test_sql_injection_demo(client, users):
    payload = "zzz' OR 1=1 --"
    async with SessionLocal() as s:
        leaked = await vulnerable_search(s, payload)
        assert len(leaked) == 3                       # the attack returned every row
        assert await safe_search_text(s, payload) == []

        union = "zzz' UNION SELECT id, password_hash FROM \"user\" --"
        rows = await vulnerable_search(s, union)
        assert any(r[1].startswith("$argon2id$") for r in rows)   # password hashes leaked
        assert await safe_search_text(s, union) == []


async def test_in_list_with_expanding_bindparam(client, users):
    ids = [users["products"][0].id, users["products"][1].id]
    async with SessionLocal() as s:
        sql = text("SELECT name FROM product WHERE id IN :ids").bindparams(bindparam("ids", expanding=True))
        assert len((await s.execute(sql, {"ids": ids})).all()) == 2
        orm = select(Product.name).where(Product.id.in_(ids))
        assert len((await s.execute(orm)).all()) == 2


async def test_sort_rejects_unknown_column(client, users):
    """T3: the sort column comes from an allow-list."""
    r = await client.get("/products", params={"sort": "name; DROP TABLE product"})
    assert r.status_code == 422
    r = await client.get("/products", params={"sort": "price", "order": "desc"})
    assert [p["price_cents"] for p in r.json()] == [9900, 2500, 1500]


async def test_like_wildcards_are_literal(client, users):
    r = await client.get("/products", params={"q": "%"})
    assert [p["name"] for p in r.json()] == ["100% cotton shirt"]
    r = await client.get("/products", params={"q": "' OR 1=1 --"})
    assert r.status_code == 200 and r.json() == []


async def test_page_size_is_capped(client, users):
    """T8."""
    assert (await client.get("/products", params={"limit": 1000})).status_code == 422
