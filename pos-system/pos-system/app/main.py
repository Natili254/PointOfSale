from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Optional

from fastapi import Depends, FastAPI, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import inspect, text

from . import models, schemas, services
from .database import Base, engine, get_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)  # swap for Alembic migrations before production
    additions = {
        "products": {"buying_price_cents": "INTEGER", "category": "VARCHAR(50) DEFAULT 'Other'"},
        "stock_movements": {"buying_price_cents": "INTEGER"},
        "sale_items": {"unit_cost_cents": "INTEGER"},
    }
    with engine.begin() as connection:
        for table, columns in additions.items():
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for column, sql_type in columns.items():
                if column not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
                    if table == "products" and column == "category":
                        connection.execute(text("""UPDATE products SET category = CASE
                            WHEN sku LIKE 'BRD%' THEN 'Bakery'
                            WHEN sku LIKE 'MLK%' OR sku LIKE 'EGG%' THEN 'Dairy & Eggs'
                            WHEN sku LIKE 'SUG%' OR sku LIKE 'FLR%' OR sku LIKE 'RIC%' THEN 'Pantry & Dry Goods'
                            WHEN sku LIKE 'OIL%' OR sku LIKE 'TEA%' THEN 'Food & Grocery'
                            WHEN sku LIKE 'SOP%' THEN 'Household Cleaning'
                            WHEN sku LIKE 'SOD%' OR sku LIKE 'WTR%' THEN 'Beverages'
                            WHEN sku LIKE 'AIR%' THEN 'Services & Airtime'
                            ELSE 'Other' END"""))
    yield


app = FastAPI(title="Mini-mart POS", version="0.1.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse("app/static/index.html")


@app.exception_handler(services.POSError)
async def pos_error_handler(_, exc: services.POSError):
    return JSONResponse(status_code=exc.status, content={"error": exc.code, "message": exc.message})


@app.get("/health")
def health():
    return {"status": "ok"}


# ---------- products & stock ----------

def _product_out(p: models.Product, stock: int) -> schemas.ProductOut:
    return schemas.ProductOut(
        id=p.id, product_index=p.id, sku=p.sku, name=p.name, price_cents=p.price_cents,
        reorder_level=p.reorder_level, stock=stock, buying_price_cents=p.buying_price_cents,
        category=p.category,
    )


@app.post("/products", response_model=schemas.ProductOut, status_code=201)
def create_product(body: schemas.ProductCreateIn, db: Session = Depends(get_db)):
    product = services.create_product(db, body)
    return _product_out(product, services.stock_on_hand(db, product.id))


@app.get("/products", response_model=list[schemas.ProductOut])
def list_products(low_stock: bool = False, q: str = Query(default="", max_length=200),
                  category: Optional[str] = None, db: Session = Depends(get_db)):
    return [_product_out(p, s) for p, s in services.products_with_stock(db, only_low=low_stock, search=q, category=category)]


@app.post("/products/{product_id}/stock", response_model=schemas.StockOut)
def receive_stock(product_id: int, body: schemas.ReceiveIn, db: Session = Depends(get_db)):
    stock = services.receive_stock(db, product_id, body.qty, body.note, body.buying_price_cents)
    return schemas.StockOut(product_id=product_id, stock=stock)


@app.post("/stock/restock", response_model=schemas.RestockOut, status_code=201)
def receive_stock_batch(body: schemas.RestockIn, db: Session = Depends(get_db)):
    return services.receive_stock_batch(db, body)


# ---------- sales ----------

@app.post("/sales", response_model=schemas.SaleOut, status_code=201)
def create_sale(body: schemas.SaleIn, response: Response, db: Session = Depends(get_db)):
    sale, created = services.create_sale(db, body)
    if not created:
        response.status_code = 200  # idempotent replay
    return sale


@app.get("/sales/{sale_id}", response_model=schemas.SaleOut)
def get_sale(sale_id: int, db: Session = Depends(get_db)):
    return services.get_sale(db, sale_id)


@app.post("/sales/{sale_id}/void", response_model=schemas.SaleOut)
def void_sale(sale_id: int, body: schemas.VoidIn, db: Session = Depends(get_db)):
    return services.void_sale(db, sale_id, body.reason)


# ---------- reports ----------

@app.get("/reports/daily", response_model=schemas.DailyReport)
def daily_report(day: Optional[date] = None, db: Session = Depends(get_db)):
    return services.daily_report(db, day or datetime.now(services.TZ).date())


@app.get("/reports/monthly")
def monthly_report(month: str = Query(pattern=r"^\d{4}-\d{2}$"), db: Session = Depends(get_db)):
    return services.monthly_report(db, month)


@app.get("/reports/analytics")
def sales_analytics(month: str = Query(pattern=r"^\d{4}-\d{2}$"), db: Session = Depends(get_db)):
    return services.sales_analytics(db, month)


@app.post("/reports/ai-review")
async def ai_review(month: str = Query(pattern=r"^\d{4}-\d{2}$"), db: Session = Depends(get_db)):
    return await services.ai_sales_review(db, month)
