"""Seed a demo mini-mart catalogue. Run from the project root: python -m scripts.seed"""
from sqlalchemy import select

from app import models as m
from app.database import Base, SessionLocal, engine

# (sku, name, price in KES, reorder level, opening stock)
CATALOG = [
    ("BRD-001", "White Bread 400g", 65, 10, 40),
    ("MLK-001", "Fresh Milk 500ml", 60, 12, 48),
    ("SUG-001", "Sugar 1kg", 190, 8, 30),
    ("FLR-001", "Maize Flour 2kg", 190, 10, 40),
    ("OIL-001", "Cooking Oil 1L", 330, 6, 24),
    ("RIC-001", "Rice 1kg", 180, 8, 30),
    ("TEA-001", "Tea Leaves 100g", 80, 6, 24),
    ("EGG-001", "Eggs (tray of 30)", 480, 4, 12),
    ("SOP-001", "Bar Soap 800g", 150, 6, 20),
    ("SOD-001", "Soda 500ml", 60, 24, 96),
    ("WTR-001", "Drinking Water 500ml", 50, 24, 96),
    ("AIR-001", "Scratch Card KES 100", 100, 10, 50),
]

CATEGORIES = {
    "BRD-001": "Bakery", "MLK-001": "Dairy & Eggs", "SUG-001": "Pantry & Dry Goods",
    "FLR-001": "Pantry & Dry Goods", "OIL-001": "Food & Grocery", "RIC-001": "Pantry & Dry Goods",
    "TEA-001": "Food & Grocery", "EGG-001": "Dairy & Eggs", "SOP-001": "Household Cleaning",
    "SOD-001": "Beverages", "WTR-001": "Beverages", "AIR-001": "Services & Airtime",
}


def main() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        added = 0
        for sku, name, price_kes, reorder, opening in CATALOG:
            if db.scalar(select(m.Product.id).where(m.Product.sku == sku)):
                continue
            p = m.Product(sku=sku, name=name, price_cents=price_kes * 100,
                          reorder_level=reorder, category=CATEGORIES[sku])
            db.add(p)
            db.flush()
            db.add(m.StockMovement(product_id=p.id, qty_delta=opening, reason="RECEIVE", note="opening stock"))
            added += 1
        db.commit()
    print(f"Seeded {added} products ({len(CATALOG) - added} already present).")


if __name__ == "__main__":
    main()
