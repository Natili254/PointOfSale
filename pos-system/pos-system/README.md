# Mini-mart POS

Standalone point-of-sale backend for a small shop. FastAPI + SQLAlchemy, SQLite by default,
Postgres-ready (`POS_DATABASE_URL`).

## Run

```bash
pip install -r requirements.txt
python -m scripts.seed                 # demo catalogue + opening stock
uvicorn app.main:app --reload          # docs at http://localhost:8000/docs
python -m pytest                       # tests
```

## Design decisions (the parts that matter when you scale)

- **Stock is a ledger.** `stock_movements` is append-only; stock on hand is `SUM(qty_delta)`.
  Sales, voids, and deliveries are all just rows, so audits and ML training data come for free.
- **Idempotent sales.** The client generates `idempotency_key` per sale. Retrying (or syncing
  an offline queue twice) returns the original sale instead of double-deducting stock.
- **M-Pesa receipt codes are unique**, so one payment can never settle two sales.
- **Money is integer cents.** No floats anywhere.
- **`occurred_at` vs `created_at`.** When the sale happened on the till vs when the server
  received it. Reports use `occurred_at`, which is what offline sync needs.
- **Receipts are snapshots.** `sale_items` copies sku, name, and price at time of sale.

## Known limits (deliberate, next to fix)

- Stock check and insert are not row-locked. SQLite serializes writes so it's safe here; on
  Postgres add `SELECT ... FOR UPDATE` on the products involved.
- Replaying a key with a *different* payload returns the original sale; storing a payload hash
  would let you reject that.
- No auth yet; `cashier` is a plain string.
- Tables are created with `create_all`; switch to Alembic before the first real deployment.

## Product costs and profit reporting

Use **Admin → Restocking → Add new product** to enter a new SKU, name, selling price,
buying price, opening stock, and reorder level. Existing products can be added to restock
receipts with their received quantity and unit buying price. Sale records snapshot a weighted
average purchase cost, and monthly reports show cost of goods and gross profit. Gross profit
does not include rent, wages, or other operating expenses. Reports flag sales for which purchase
cost has not been recorded.

Products use these categories: Food & Grocery, Fresh Produce, Meat & Seafood, Dairy & Eggs,
Bakery, Pantry & Dry Goods, Snacks & Confectionery, Beverages, Household Cleaning,
Home & Kitchen, Personal Care & Beauty, Health & Pharmacy, Baby & Kids, Clothing & Footwear,
Electronics & Accessories, Stationery & Office, Toys & Games, Pet Supplies, Automotive,
Hardware & DIY, Garden & Outdoor, Sports & Fitness, Gifts & Seasonal, Services & Airtime,
and Other.
