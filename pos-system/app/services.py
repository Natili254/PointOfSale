import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models as m
from .schemas import ProductCreateIn, SaleIn

# Business-day boundaries; default East Africa Time (UTC+3).
TZ = timezone(timedelta(hours=int(os.getenv("POS_TZ_OFFSET_HOURS", "3"))))


class POSError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


# ---------- products & stock ----------

def _stock_subquery():
    return (
        select(
            m.StockMovement.product_id.label("product_id"),
            func.sum(m.StockMovement.qty_delta).label("qty"),
        )
        .group_by(m.StockMovement.product_id)
        .subquery()
    )


def products_with_stock(db: Session, only_low: bool = False, search: str = "", category: str | None = None):
    s = _stock_subquery()
    qty = func.coalesce(s.c.qty, 0)
    q = (
        select(m.Product, qty.label("stock"))
        .outerjoin(s, s.c.product_id == m.Product.id)
        .where(m.Product.active)
        .order_by(m.Product.id)
    )
    if search.strip():
        from sqlalchemy import or_
        term = search.strip()
        filters = [m.Product.name.ilike(f"%{term}%"), m.Product.sku.ilike(f"%{term}%")]
        if term.isdigit():
            filters.append(m.Product.id == int(term))
        q = q.where(or_(*filters))
    if category:
        q = q.where(m.Product.category == category)
    if only_low:
        q = q.where(qty <= m.Product.reorder_level)
    return db.execute(q).all()


def stock_on_hand(db: Session, product_id: int) -> int:
    return db.scalar(
        select(func.coalesce(func.sum(m.StockMovement.qty_delta), 0)).where(
            m.StockMovement.product_id == product_id
        )
    )


def create_product(db: Session, data: ProductCreateIn) -> m.Product:
    if db.scalar(select(m.Product.id).where(m.Product.sku == data.sku)):
        raise POSError("duplicate_sku", f"SKU '{data.sku}' already exists", 409)
    if data.initial_stock and not data.buying_price_cents:
        raise POSError("buying_price_required", "Buying price is required when adding opening stock")
    product = m.Product(**data.model_dump(exclude={"initial_stock"}))
    db.add(product)
    db.flush()
    if data.initial_stock:
        db.add(m.StockMovement(
            product_id=product.id, qty_delta=data.initial_stock, reason="RECEIVE",
            buying_price_cents=data.buying_price_cents, note="Initial stock",
        ))
    db.commit()
    return product


def receive_stock(db: Session, product_id: int, qty: int, note: str | None, buying_price_cents: int | None = None) -> int:
    product = db.get(m.Product, product_id)
    if not product:
        raise POSError("unknown_product", f"Product {product_id} not found", 404)
    if buying_price_cents:
        product.buying_price_cents = buying_price_cents
    db.add(m.StockMovement(product_id=product_id, qty_delta=qty, reason="RECEIVE", note=note,
                           buying_price_cents=buying_price_cents))
    db.commit()
    return stock_on_hand(db, product_id)


def receive_stock_batch(db: Session, data) -> dict:
    year, month = map(int, data.period.split("-"))
    if not 1 <= month <= 12:
        raise POSError("invalid_period", "Restocking period must be a valid month")
    quantities: dict[int, int] = defaultdict(int)
    purchase_values: dict[int, int] = defaultdict(int)
    for line in data.items:
        quantities[line.product_id] += line.qty
        purchase_values[line.product_id] += line.qty * line.buying_price_cents
    products = {p.id: p for p in db.scalars(select(m.Product).where(
        m.Product.id.in_(quantities), m.Product.active
    ))}
    missing = sorted(set(quantities) - set(products))
    if missing:
        raise POSError("unknown_product", "Unknown product index(es): " + ", ".join(map(str, missing)), 404)
    for product_id, qty in quantities.items():
        average_cost = round(purchase_values[product_id] / qty)
        products[product_id].buying_price_cents = average_cost
        note = f"Restock {data.period}"
        if data.note:
            note += f" · {data.note.strip()}"
        db.add(m.StockMovement(product_id=product_id, qty_delta=qty, reason="RECEIVE", note=note[:200],
                               buying_price_cents=average_cost))
    db.commit()
    return {"period": data.period, "items": [{
        "product_id": product_id, "product_index": product_id,
        "sku": products[product_id].sku, "name": products[product_id].name,
        "received": qty, "stock": stock_on_hand(db, product_id),
    } for product_id, qty in quantities.items()]}


def average_buying_cost(db: Session, product_id: int, sale_time: datetime) -> int | None:
    total_qty, total_cost = db.execute(select(
        func.coalesce(func.sum(m.StockMovement.qty_delta), 0),
        func.coalesce(func.sum(m.StockMovement.qty_delta * m.StockMovement.buying_price_cents), 0),
    ).where(m.StockMovement.product_id == product_id,
            m.StockMovement.reason == "RECEIVE",
            m.StockMovement.buying_price_cents.is_not(None),
            m.StockMovement.created_at < sale_time)).one()
    return round(total_cost / total_qty) if total_qty else None


# ---------- sales ----------

def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return m.utcnow()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(timezone.utc)


def _find_by_key(db: Session, key: str) -> m.Sale | None:
    return db.scalar(select(m.Sale).where(m.Sale.idempotency_key == key))


def create_sale(db: Session, data: SaleIn) -> tuple[m.Sale, bool]:
    """Returns (sale, created). Replaying the same idempotency key returns the original sale."""
    existing = _find_by_key(db, data.idempotency_key)
    if existing:
        return existing, False

    wanted: dict[str, int] = defaultdict(int)
    for item in data.items:
        wanted[item.sku] += item.qty

    products = {
        p.sku: p
        for p in db.scalars(
            select(m.Product).where(m.Product.sku.in_(wanted), m.Product.active)
        )
    }
    missing = sorted(set(wanted) - set(products))
    if missing:
        raise POSError("unknown_product", f"Unknown or inactive SKU(s): {', '.join(missing)}", 404)

    total = 0
    for sku, qty in wanted.items():
        available = stock_on_hand(db, products[sku].id)
        if available < qty:
            raise POSError(
                "insufficient_stock",
                f"{products[sku].name}: requested {qty}, only {available} in stock",
                409,
            )
        total += products[sku].price_cents * qty

    paid = sum(p.amount_cents for p in data.payments)
    non_cash = sum(p.amount_cents for p in data.payments if p.method != "CASH")
    if paid < total:
        raise POSError("underpaid", f"Total is {total}, payments cover only {paid}", 422)
    if non_cash > total:
        raise POSError("overpaid_non_cash", "Only cash can exceed the sale total (change)", 422)

    sale_time = _to_utc(data.occurred_at)
    sale = m.Sale(
        idempotency_key=data.idempotency_key,
        cashier=data.cashier,
        total_cents=total,
        change_cents=paid - total,
        occurred_at=sale_time,
    )
    db.add(sale)
    db.flush()

    for sku, qty in wanted.items():
        p = products[sku]
        unit_cost = average_buying_cost(db, p.id, sale_time)
        db.add(
            m.SaleItem(
                sale_id=sale.id, product_id=p.id, sku=p.sku, name=p.name,
                qty=qty, unit_price_cents=p.price_cents, unit_cost_cents=unit_cost,
            )
        )
        db.add(m.StockMovement(product_id=p.id, qty_delta=-qty, reason="SALE", sale_id=sale.id,
                               buying_price_cents=unit_cost))
    for pay in data.payments:
        db.add(
            m.Payment(
                sale_id=sale.id, method=pay.method,
                amount_cents=pay.amount_cents, reference=pay.reference,
            )
        )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Either a concurrent request won the idempotency key, or an M-Pesa
        # receipt code is already attached to another sale.
        existing = _find_by_key(db, data.idempotency_key)
        if existing:
            return existing, False
        raise POSError(
            "duplicate_payment_reference",
            "This M-Pesa reference is already linked to another sale",
            409,
        )
    return sale, True


def get_sale(db: Session, sale_id: int) -> m.Sale:
    sale = db.get(m.Sale, sale_id)
    if not sale:
        raise POSError("sale_not_found", f"Sale {sale_id} not found", 404)
    return sale


def void_sale(db: Session, sale_id: int, reason: str) -> m.Sale:
    sale = get_sale(db, sale_id)
    if sale.status == "VOIDED":
        raise POSError("already_voided", f"Sale {sale_id} is already voided", 409)
    sale.status = "VOIDED"
    sale.void_reason = reason
    for item in sale.items:
        db.add(
            m.StockMovement(
                product_id=item.product_id, qty_delta=item.qty, reason="VOID", sale_id=sale.id
            )
        )
    db.commit()
    return sale


# ---------- reporting ----------

def daily_report(db: Session, day: date) -> dict:
    start = datetime.combine(day, time.min, tzinfo=TZ).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    in_day = (
        m.Sale.status == "COMPLETED",
        m.Sale.occurred_at >= start,
        m.Sale.occurred_at < end,
    )
    count, revenue, change = db.execute(
        select(
            func.count(m.Sale.id),
            func.coalesce(func.sum(m.Sale.total_cents), 0),
            func.coalesce(func.sum(m.Sale.change_cents), 0),
        ).where(*in_day)
    ).one()

    sale_ids = select(m.Sale.id).where(*in_day)
    by_method = dict(
        db.execute(
            select(m.Payment.method, func.sum(m.Payment.amount_cents))
            .where(m.Payment.sale_id.in_(sale_ids))
            .group_by(m.Payment.method)
        ).all()
    )
    top = db.execute(
        select(m.SaleItem.sku, m.SaleItem.name, func.sum(m.SaleItem.qty).label("qty"))
        .where(m.SaleItem.sale_id.in_(sale_ids))
        .group_by(m.SaleItem.sku, m.SaleItem.name)
        .order_by(func.sum(m.SaleItem.qty).desc())
        .limit(5)
    ).all()

    units, priced_units, cogs = db.execute(select(
        func.coalesce(func.sum(m.SaleItem.qty), 0),
        func.coalesce(func.sum(m.SaleItem.qty).filter(m.SaleItem.unit_cost_cents.is_not(None)), 0),
        func.coalesce(func.sum(m.SaleItem.qty * m.SaleItem.unit_cost_cents), 0),
    ).where(m.SaleItem.sale_id.in_(sale_ids))).one()
    full_costs = priced_units == units

    return {
        "day": day,
        "sales_count": count,
        "revenue_cents": revenue,
        "cash_cents": by_method.get("CASH", 0) - change,  # cash kept = cash tendered - change given
        "mpesa_cents": by_method.get("MPESA", 0),
        "top_items": [{"sku": r.sku, "name": r.name, "qty": r.qty} for r in top],
        "cost_of_goods_cents": cogs if priced_units else None,
        "gross_profit_cents": revenue - cogs if full_costs else None,
        "cost_coverage_percent": round(priced_units * 100 / units, 1) if units else 0,
    }


def _month_range(month: str) -> tuple[date, date, datetime, datetime]:
    year, number = map(int, month.split("-"))
    if not 1 <= number <= 12:
        raise POSError("invalid_month", "Month must be between 01 and 12")
    first = date(year, number, 1)
    after = date(year + (number == 12), 1 if number == 12 else number + 1, 1)
    start = datetime.combine(first, time.min, tzinfo=TZ).astimezone(timezone.utc)
    end = datetime.combine(after, time.min, tzinfo=TZ).astimezone(timezone.utc)
    return first, after, start, end


def monthly_report(db: Session, month: str) -> dict:
    _, _, start, end = _month_range(month)
    boundaries = db.execute(select(
        m.StockMovement.product_id,
        func.coalesce(func.sum(m.StockMovement.qty_delta).filter(m.StockMovement.created_at < start), 0).label("opening"),
        func.coalesce(func.sum(m.StockMovement.qty_delta).filter(m.StockMovement.created_at < end), 0).label("closing"),
    ).group_by(m.StockMovement.product_id)).all()
    values = {r.product_id: (r.opening, r.closing) for r in boundaries}
    products = db.scalars(select(m.Product).where(m.Product.active).order_by(m.Product.id)).all()
    stock_rows = [{"product_index": p.id, "sku": p.sku, "name": p.name, "category": p.category,
                   "opening_stock": values.get(p.id, (0, 0))[0],
                   "closing_stock": values.get(p.id, (0, 0))[1],
                   "reorder_level": p.reorder_level} for p in products]
    count, revenue = db.execute(select(
        func.count(m.Sale.id), func.coalesce(func.sum(m.Sale.total_cents), 0)
    ).where(m.Sale.status == "COMPLETED", m.Sale.occurred_at >= start, m.Sale.occurred_at < end)).one()
    sale_ids = select(m.Sale.id).where(m.Sale.status == "COMPLETED", m.Sale.occurred_at >= start, m.Sale.occurred_at < end)
    units, priced_units, cogs = db.execute(select(
        func.coalesce(func.sum(m.SaleItem.qty), 0),
        func.coalesce(func.sum(m.SaleItem.qty).filter(m.SaleItem.unit_cost_cents.is_not(None)), 0),
        func.coalesce(func.sum(m.SaleItem.qty * m.SaleItem.unit_cost_cents), 0),
    ).where(m.SaleItem.sale_id.in_(sale_ids))).one()
    return {"month": month, "sales_count": count, "revenue_cents": revenue, "stock": stock_rows,
            "units_sold": units, "cost_coverage_percent": round(priced_units * 100 / units, 1) if units else 0,
            "cost_of_goods_cents": cogs if priced_units else None,
            "gross_profit_cents": revenue - cogs if priced_units == units else None}


def sales_analytics(db: Session, month: str) -> dict:
    report = monthly_report(db, month)
    _, _, start, end = _month_range(month)
    sale_ids = select(m.Sale.id).where(m.Sale.status == "COMPLETED", m.Sale.occurred_at >= start, m.Sale.occurred_at < end)
    top = db.execute(select(
        m.SaleItem.product_id, m.SaleItem.sku, m.SaleItem.name,
        func.sum(m.SaleItem.qty).label("units"),
        func.coalesce(func.sum(m.SaleItem.qty).filter(m.SaleItem.unit_cost_cents.is_not(None)), 0).label("priced_units"),
        func.sum(m.SaleItem.qty * m.SaleItem.unit_price_cents).label("revenue_cents"),
        func.sum(m.SaleItem.qty * m.SaleItem.unit_cost_cents).label("cost_cents"),
    ).where(m.SaleItem.sale_id.in_(sale_ids)).group_by(
        m.SaleItem.product_id, m.SaleItem.sku, m.SaleItem.name
    ).order_by(func.sum(m.SaleItem.qty).desc()).limit(10)).all()
    low = [p for p in report["stock"] if p["closing_stock"] <= p["reorder_level"]]
    observations = []
    if not report["sales_count"]:
        observations.append("No completed sales were recorded for this month.")
    else:
        observations.append(f"{report['sales_count']} completed sales generated KSh {report['revenue_cents'] / 100:,.2f} in revenue.")
        if top:
            observations.append(f"{top[0].name} was the top seller with {top[0].units} units.")
    if low:
        observations.append(f"{len(low)} products are at or below reorder level: " + ", ".join(p["name"] for p in low[:5]) + ".")
    elif report["stock"]:
        observations.append("All products are above their reorder levels at month end.")
    if report["gross_profit_cents"] is not None:
        observations.append(f"Estimated gross profit was KSh {report['gross_profit_cents'] / 100:,.2f} after product costs.")
    elif report["units_sold"]:
        observations.append(f"Product costs are recorded for {report['cost_coverage_percent']:.1f}% of units sold; gross profit is incomplete.")
    return {"month": month, "sales_count": report["sales_count"], "revenue_cents": report["revenue_cents"],
            "cost_of_goods_cents": report["cost_of_goods_cents"],
            "gross_profit_cents": report["gross_profit_cents"],
            "cost_coverage_percent": report["cost_coverage_percent"],
            "top_products": [{"product_index": r.product_id, "sku": r.sku, "name": r.name,
                              "units_sold": r.units, "revenue_cents": r.revenue_cents,
                              "cost_cents": r.cost_cents,
                              "gross_profit_cents": (r.revenue_cents - r.cost_cents)
                              if r.priced_units == r.units and r.units else None} for r in top],
            "low_stock": low, "review": observations}


async def ai_sales_review(db: Session, month: str) -> dict:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise POSError("ai_not_configured", "Set OPENAI_API_KEY to enable AI reviews; the standard sales review remains available.", 503)
    import httpx
    data = sales_analytics(db, month)
    model = os.getenv("POS_AI_MODEL", "gpt-4.1-mini")
    prompt = ("Review this mini-mart monthly sales and stock summary. Give concise practical observations "
              "about sales, popular products, and replenishment. Do not invent missing data.\n" + str(data))
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post("https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {api_key}"}, json={"model": model, "input": prompt})
    if response.is_error:
        raise POSError("ai_review_failed", f"AI review request failed ({response.status_code}).", 502)
    result = response.json()
    output = result.get("output_text") or "\n".join(
        part.get("text", "") for item in result.get("output", []) for part in item.get("content", []) if part.get("type") == "output_text")
    return {"month": month, "provider": "OpenAI", "model": model, "review": output}
