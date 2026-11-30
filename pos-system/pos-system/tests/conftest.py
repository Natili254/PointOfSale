import os
import tempfile

# Must be set before the app is imported so the engine points at a throwaway DB.
os.environ["POS_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def shop(client):
    """Bread: 10 in stock @ KES 65. Milk: 3 in stock @ KES 60 (already below reorder level)."""
    ids = {}
    for sku, name, price, stock in [("BRD", "Bread", 6500, 10), ("MLK", "Milk", 6000, 3)]:
        pid = client.post(
            "/products", json={"sku": sku, "name": name, "price_cents": price, "reorder_level": 5}
        ).json()["id"]
        client.post(f"/products/{pid}/stock", json={"qty": stock})
        ids[sku] = pid
    return ids
