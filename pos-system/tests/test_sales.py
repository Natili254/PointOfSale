def stock_of(client, pid):
    return next(p["stock"] for p in client.get("/products").json() if p["id"] == pid)


def sale_body(key="key-00000001", items=None, payments=None):
    return {
        "idempotency_key": key,
        "cashier": "amina",
        "items": items or [{"sku": "BRD", "qty": 2}, {"sku": "MLK", "qty": 1}],  # 13000 + 6000
        "payments": payments or [{"method": "CASH", "amount_cents": 20000}],
    }


def test_sale_deducts_stock_and_returns_change(client, shop):
    r = client.post("/sales", json=sale_body())
    assert r.status_code == 201
    body = r.json()
    assert body["total_cents"] == 19000
    assert body["change_cents"] == 1000
    assert stock_of(client, shop["BRD"]) == 8
    assert stock_of(client, shop["MLK"]) == 2


def test_replaying_same_idempotency_key_does_not_double_deduct(client, shop):
    first = client.post("/sales", json=sale_body())
    second = client.post("/sales", json=sale_body())
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert stock_of(client, shop["BRD"]) == 8


def test_insufficient_stock_is_rejected_and_nothing_changes(client, shop):
    r = client.post("/sales", json=sale_body(items=[{"sku": "MLK", "qty": 4}]))
    assert r.status_code == 409
    assert r.json()["error"] == "insufficient_stock"
    assert stock_of(client, shop["MLK"]) == 3
    assert client.get("/sales/1").status_code == 404


def test_underpaid_sale_is_rejected(client, shop):
    r = client.post("/sales", json=sale_body(payments=[{"method": "CASH", "amount_cents": 100}]))
    assert r.status_code == 422
    assert r.json()["error"] == "underpaid"


def test_mpesa_requires_reference(client, shop):
    r = client.post(
        "/sales", json=sale_body(payments=[{"method": "MPESA", "amount_cents": 19000}])
    )
    assert r.status_code == 422


def test_same_mpesa_reference_cannot_pay_two_sales(client, shop):
    pay = [{"method": "MPESA", "amount_cents": 6500, "reference": "SKL4X9ABC1"}]
    items = [{"sku": "BRD", "qty": 1}]
    assert client.post("/sales", json=sale_body("key-00000001", items, pay)).status_code == 201
    r = client.post("/sales", json=sale_body("key-00000002", items, pay))
    assert r.status_code == 409
    assert r.json()["error"] == "duplicate_payment_reference"
    assert stock_of(client, shop["BRD"]) == 9  # second attempt left no trace


def test_void_restores_stock_and_cannot_repeat(client, shop):
    sale_id = client.post("/sales", json=sale_body()).json()["id"]
    r = client.post(f"/sales/{sale_id}/void", json={"reason": "customer changed mind"})
    assert r.status_code == 200
    assert r.json()["status"] == "VOIDED"
    assert stock_of(client, shop["BRD"]) == 10
    assert client.post(f"/sales/{sale_id}/void", json={"reason": "again"}).status_code == 409


def test_low_stock_filter(client, shop):
    low = client.get("/products", params={"low_stock": True}).json()
    assert [p["sku"] for p in low] == ["MLK"]


def test_daily_report_splits_cash_and_mpesa(client, shop):
    payments = [
        {"method": "MPESA", "amount_cents": 10000, "reference": "SKL4X9ABC2"},
        {"method": "CASH", "amount_cents": 10000},
    ]
    client.post("/sales", json=sale_body(payments=payments))
    rep = client.get("/reports/daily").json()
    assert rep["sales_count"] == 1
    assert rep["revenue_cents"] == 19000
    assert rep["mpesa_cents"] == 10000
    assert rep["cash_cents"] == 9000  # 10000 tendered - 1000 change
    assert rep["top_items"][0]["sku"] == "BRD"
