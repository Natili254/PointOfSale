from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ProductCategory = Literal[
    "Food & Grocery", "Fresh Produce", "Meat & Seafood", "Dairy & Eggs", "Bakery",
    "Pantry & Dry Goods", "Snacks & Confectionery", "Beverages", "Household Cleaning",
    "Home & Kitchen", "Personal Care & Beauty", "Health & Pharmacy", "Baby & Kids",
    "Clothing & Footwear", "Electronics & Accessories", "Stationery & Office",
    "Toys & Games", "Pet Supplies", "Automotive", "Hardware & DIY", "Garden & Outdoor",
    "Sports & Fitness", "Gifts & Seasonal", "Services & Airtime", "Other",
]


class ProductIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    category: ProductCategory = "Other"
    price_cents: int = Field(gt=0)
    reorder_level: int = Field(default=5, ge=0)


class ProductCreateIn(ProductIn):
    buying_price_cents: Optional[int] = Field(default=None, gt=0)
    initial_stock: int = Field(default=0, ge=0)


class ProductOut(ProductIn):
    id: int
    product_index: int
    stock: int
    buying_price_cents: Optional[int] = None


class ReceiveIn(BaseModel):
    qty: int = Field(gt=0)
    buying_price_cents: Optional[int] = Field(default=None, gt=0)
    note: Optional[str] = Field(default=None, max_length=200)


class RestockLineIn(BaseModel):
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0)
    buying_price_cents: int = Field(gt=0)


class RestockIn(BaseModel):
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    note: Optional[str] = Field(default=None, max_length=150)
    items: list[RestockLineIn] = Field(min_length=1)


class RestockLineOut(BaseModel):
    product_id: int
    product_index: int
    sku: str
    name: str
    received: int
    stock: int


class RestockOut(BaseModel):
    period: str
    items: list[RestockLineOut]


class StockOut(BaseModel):
    product_id: int
    stock: int


class SaleItemIn(BaseModel):
    sku: str
    qty: int = Field(gt=0)


class PaymentIn(BaseModel):
    method: Literal["CASH", "MPESA"]
    amount_cents: int = Field(gt=0)
    reference: Optional[str] = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def mpesa_needs_reference(self):
        if self.method == "MPESA" and not self.reference:
            raise ValueError("MPESA payments require the M-Pesa receipt code in 'reference'")
        return self


class SaleIn(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=64)
    cashier: str = Field(min_length=1, max_length=64)
    items: list[SaleItemIn] = Field(min_length=1)
    payments: list[PaymentIn] = Field(min_length=1)
    # When the sale really happened on the till (matters once offline sync exists).
    occurred_at: Optional[datetime] = None


class SaleItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    sku: str
    name: str
    qty: int
    unit_price_cents: int


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    method: str
    amount_cents: int
    reference: Optional[str]


class SaleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    idempotency_key: str
    cashier: str
    status: str
    total_cents: int
    change_cents: int
    occurred_at: datetime
    items: list[SaleItemOut]
    payments: list[PaymentOut]


class VoidIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class TopItem(BaseModel):
    sku: str
    name: str
    qty: int


class DailyReport(BaseModel):
    day: date
    sales_count: int
    revenue_cents: int
    cash_cents: int
    mpesa_cents: int
    top_items: list[TopItem]
    cost_of_goods_cents: Optional[int] = None
    gross_profit_cents: Optional[int] = None
    cost_coverage_percent: float = 0
