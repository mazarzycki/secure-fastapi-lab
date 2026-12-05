from tests.conftest import login


async def place_order(client, headers, product_id):
    r = await client.post("/orders", headers=headers,
                          json={"product_id": product_id, "quantity": 2, "shipping_address": "1 Main Street"})
    assert r.status_code == 201, r.text
    return r.json()


async def test_cannot_read_other_users_order(client, users):
    """T2: BOLA on orders."""
    alice = await login(client, "alice@example.com", "alice-password-123")
    bob = await login(client, "bob@example.com", "bob-password-1234")
    order = await place_order(client, alice, users["products"][0].id)

    assert (await client.get(f"/orders/{order['id']}", headers=alice)).status_code == 200
    r = await client.get(f"/orders/{order['id']}", headers=bob)
    assert r.status_code == 404                                   # not 403: don't confirm it exists
    assert (await client.get("/orders/999999", headers=bob)).json() == r.json()


async def test_orders_require_login(client, users):
    assert (await client.get("/orders")).status_code == 401


async def test_order_ignores_client_price(client, users):
    """T5: price comes from the database."""
    alice = await login(client, "alice@example.com", "alice-password-123")
    lamp = users["products"][0]
    r = await client.post("/orders", headers=alice, json={
        "product_id": lamp.id, "quantity": 1, "shipping_address": "1 Main Street", "total_cents": 1})
    assert r.status_code == 422                                   # unknown field rejected
    order = await place_order(client, alice, lamp.id)
    assert order["total_cents"] == lamp.price_cents * 2


async def test_mass_assignment_blocked(client, users):
    seller = await login(client, "sam@example.com", "seller-password-12")
    pid = users["products"][0].id
    r = await client.patch(f"/products/{pid}", headers=seller, json={"price_cents": 1, "seller_id": 99})
    assert r.status_code == 422
    r = await client.patch(f"/products/{pid}", headers=seller, json={"name": "Brass desk lamp"})
    assert r.status_code == 200 and r.json()["name"] == "Brass desk lamp"


async def test_function_level_authorization(client, users):
    pid = users["products"][0].id
    buyer = await login(client, "alice@example.com", "alice-password-123")
    admin = await login(client, "ada@example.com", "admin-password-123")
    assert (await client.patch(f"/products/{pid}", headers=buyer, json={"name": "x"})).status_code == 403
    assert (await client.delete(f"/products/{pid}", headers=buyer)).status_code == 403
    assert (await client.delete(f"/products/{pid}", headers=admin)).status_code == 204


async def test_cannot_oversell(client, users):
    alice = await login(client, "alice@example.com", "alice-password-123")
    chair = users["products"][2]                       # stock = 1
    body = {"product_id": chair.id, "quantity": 1, "shipping_address": "1 Main Street"}
    assert (await client.post("/orders", headers=alice, json=body)).status_code == 201
    assert (await client.post("/orders", headers=alice, json=body)).status_code == 409
