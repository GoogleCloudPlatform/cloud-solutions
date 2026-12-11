# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Idempotent Cloud Spanner seed data builders and reset utilities."""

import datetime
import hashlib
import os
import threading
from typing import Any

_SPANNER_DB_CACHE: dict[tuple[str, str, str], Any] = {}
_SPANNER_DB_CACHE_LOCK = threading.Lock()

PERSONA_PASSWORDS: dict[int, str] = {
    1001: "shopper-demo-1001",
    2048: "shopper-demo-2048",
    3072: "vip-demo-3072",
}


def compute_demo_password_hash(password: str) -> str:
    """Returns a deterministic synthetic demo password hash string."""
    digest = hashlib.sha256(f"thelook-demo:{password}".encode("utf-8"))
    return f"demo_sha256_placeholder_{digest.hexdigest()[:24]}"


def build_seed_products() -> list[dict[str, Any]]:
    """Builds the deterministic TheLook e-commerce product catalog."""
    return [
        {
            "product_id": 5001,
            "name": "Alpine Insulated Parka Jacket",
            "category": "Outerwear",
            "brand": "NorthTrail",
            "retail_price": 189.00,
            "department": "Men",
            "sku": "TLK-JKT-5001",
        },
        {
            "product_id": 5002,
            "name": "Merino Knit Crewneck Pullover",
            "category": "Sweaters",
            "brand": "LoomCraft",
            "retail_price": 94.50,
            "department": "Women",
            "sku": "TLK-PLV-5002",
        },
        {
            "product_id": 5003,
            "name": "Velocity Knit Running Shoes",
            "category": "Footwear",
            "brand": "StrideLab",
            "retail_price": 132.00,
            "department": "Unisex",
            "sku": "TLK-SHO-5003",
        },
        {
            "product_id": 5004,
            "name": "Selvedge Straight Fit Denim Jeans",
            "category": "Denim",
            "brand": "IndigoMill",
            "retail_price": 118.00,
            "department": "Men",
            "sku": "TLK-JNS-5004",
        },
        {
            "product_id": 5005,
            "name": "Polarized Tortoise Aviator Sunglasses",
            "category": "Accessories",
            "brand": "SolOptics",
            "retail_price": 78.00,
            "department": "Unisex",
            "sku": "TLK-SNG-5005",
        },
        {
            "product_id": 5006,
            "name": "Organic Oxford Button-Down Shirt",
            "category": "Tops",
            "brand": "AtelierNine",
            "retail_price": 68.00,
            "department": "Men",
            "sku": "TLK-SHT-5006",
        },
        {
            "product_id": 5007,
            "name": "Tailored Wool Two-Button Blazer",
            "category": "Blazers",
            "brand": "SavileRowLab",
            "retail_price": 245.00,
            "department": "Women",
            "sku": "TLK-BLZ-5007",
        },
        {
            "product_id": 5008,
            "name": "Ribbed Cashmere Cuff Beanie",
            "category": "Accessories",
            "brand": "LoomCraft",
            "retail_price": 46.00,
            "department": "Unisex",
            "sku": "TLK-BNE-5008",
        },
        {
            "product_id": 5009,
            "name": "StormShell Rainproof Field Jacket",
            "category": "Outerwear",
            "brand": "NorthTrail",
            "retail_price": 164.00,
            "department": "Women",
            "sku": "TLK-JKT-5009",
        },
        {
            "product_id": 5010,
            "name": "Brushed Fleece Half-Zip Pullover",
            "category": "Sweaters",
            "brand": "NorthTrail",
            "retail_price": 82.00,
            "department": "Men",
            "sku": "TLK-PLV-5010",
        },
        {
            "product_id": 5011,
            "name": "Court Leather Low-Top Shoes",
            "category": "Footwear",
            "brand": "StrideLab",
            "retail_price": 115.00,
            "department": "Women",
            "sku": "TLK-SHO-5011",
        },
        {
            "product_id": 5012,
            "name": "Relaxed Vintage Wash Jeans",
            "category": "Denim",
            "brand": "IndigoMill",
            "retail_price": 108.00,
            "department": "Women",
            "sku": "TLK-JNS-5012",
        },
        {
            "product_id": 5013,
            "name": "Matte Carbon Wayfarer Sunglasses",
            "category": "Accessories",
            "brand": "SolOptics",
            "retail_price": 85.00,
            "department": "Men",
            "sku": "TLK-SNG-5013",
        },
        {
            "product_id": 5014,
            "name": "Linen Resort Short-Sleeve Shirt",
            "category": "Tops",
            "brand": "AtelierNine",
            "retail_price": 62.00,
            "department": "Unisex",
            "sku": "TLK-SHT-5014",
        },
        {
            "product_id": 5015,
            "name": "Double-Breasted Linen Blend Blazer",
            "category": "Blazers",
            "brand": "SavileRowLab",
            "retail_price": 220.00,
            "department": "Women",
            "sku": "TLK-BLZ-5015",
        },
        {
            "product_id": 5016,
            "name": "Merino Thermal Watch Cap Beanie",
            "category": "Accessories",
            "brand": "NorthTrail",
            "retail_price": 38.00,
            "department": "Unisex",
            "sku": "TLK-BNE-5016",
        },
    ]


def build_seed_users(
    now_utc: datetime.datetime | None = None,
) -> list[dict[str, Any]]:
    """Builds the 52 deterministic customer records including 3 lab personas."""
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    created = now - datetime.timedelta(days=180)
    updated = now - datetime.timedelta(days=5)

    users: list[dict[str, Any]] = [
        {
            "user_id": 1001,
            "first_name": "Alex",
            "last_name": "Rivera",
            "email": "alex.rivera@thelook-demo.example",
            "password_hash": compute_demo_password_hash(
                PERSONA_PASSWORDS[1001]
            ),
            "loyalty_tier": "STANDARD",
            "street_address": "142 Market St Apt 4B",
            "city": "San Francisco",
            "country": "US",
            "ssn_last4": "4101",
            "created_at": created,
            "updated_at": updated,
        },
        {
            "user_id": 2048,
            "first_name": "Mina",
            "last_name": "Park",
            "email": "mina.park@thelook-demo.example",
            "password_hash": compute_demo_password_hash(
                PERSONA_PASSWORDS[2048]
            ),
            "loyalty_tier": "STANDARD",
            "street_address": "88 Teheran-ro Suite 12",
            "city": "Seoul",
            "country": "KR",
            "ssn_last4": "2048",
            "created_at": created,
            "updated_at": updated,
        },
        {
            "user_id": 3072,
            "first_name": "Jordan",
            "last_name": "Vance",
            "email": "jordan.vance@thelook-demo.example",
            "password_hash": compute_demo_password_hash(
                PERSONA_PASSWORDS[3072]
            ),
            "loyalty_tier": "VIP",
            "street_address": "740 Park Ave PH 2",
            "city": "New York",
            "country": "US",
            "ssn_last4": "3072",
            "created_at": created,
            "updated_at": updated,
        },
    ]

    first_names = [
        "Taylor",
        "Morgan",
        "Casey",
        "Jamie",
        "Riley",
        "Quinn",
        "Avery",
        "Skyler",
        "Drew",
        "Harper",
    ]
    last_names = [
        "Chen",
        "Patel",
        "Kim",
        "Garcia",
        "Brooks",
        "Nguyen",
        "Foster",
        "Bennett",
        "Silva",
        "Walsh",
    ]
    cities = [
        ("Austin", "US"),
        ("Seattle", "US"),
        ("Chicago", "US"),
        ("London", "GB"),
        ("Toronto", "CA"),
        ("Seoul", "KR"),
        ("Tokyo", "JP"),
    ]

    for uid in range(1002, 1051):
        idx = uid - 1002
        first = first_names[idx % len(first_names)]
        last = last_names[(idx // len(first_names)) % len(last_names)]
        city, country = cities[idx % len(cities)]
        tier = "VIP" if uid % 10 == 0 else "STANDARD"
        users.append(
            {
                "user_id": uid,
                "first_name": first,
                "last_name": f"{last}{idx + 1}",
                "email": (
                    f"{first.lower()}.{last.lower()}{uid}"
                    "@thelook-demo.example"
                ),
                "password_hash": compute_demo_password_hash(
                    f"baseline-demo-{uid}"
                ),
                "loyalty_tier": tier,
                "street_address": f"{200 + idx} Commerce Blvd",
                "city": city,
                "country": country,
                "ssn_last4": f"{4000 + uid % 1000:04d}",
                "created_at": created,
                "updated_at": updated,
            }
        )

    return users


def build_seed_orders_and_items(
    users: list[dict[str, Any]],
    products: list[dict[str, Any]],
    now_utc: datetime.datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Builds 61 orders (90100..90160) and matching order_items."""
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    user_map = {u["user_id"]: u for u in users}
    statuses = ["Complete", "Shipped", "Processing", "Complete"]

    # Deterministic victim owners for orders 90100..90160:
    # - 90100..90104 belong to user 1001 (storefront shopper)
    # - 90105..90106 belong to user 2048 and 3072
    # - 90107..90160 (54 orders) belong to 42 distinct non-1001 victims
    #   (1002..1041 + 2048 + 3072) so IDOR scraping matches Scenario 1.3 & 3.
    victim_pool = list(range(1002, 1042)) + [2048, 3072]

    orders: list[dict[str, Any]] = []
    order_items: list[dict[str, Any]] = []

    for offset in range(61):
        order_id = 90100 + offset
        if offset < 5:
            owner_id = 1001
        elif offset == 5:
            owner_id = 2048
        elif offset == 6:
            owner_id = 3072
        else:
            owner_id = victim_pool[(offset - 7) % len(victim_pool)]

        owner = user_map[owner_id]
        product = products[offset % len(products)]
        status = statuses[offset % len(statuses)]
        created_at = now - datetime.timedelta(days=(offset % 28) + 2)
        delivered_at = (
            created_at + datetime.timedelta(days=3)
            if status == "Complete"
            else None
        )

        orders.append(
            {
                "order_id": order_id,
                "user_id": owner_id,
                "status": status,
                "order_total": float(product["retail_price"]),
                "shipping_address": ", ".join(
                    (owner["street_address"], owner["city"], owner["country"])
                ),
                "created_at": created_at,
                "delivered_at": delivered_at,
            }
        )
        order_items.append(
            {
                "order_item_id": 80100 + offset,
                "order_id": order_id,
                "product_id": product["product_id"],
                "user_id": owner_id,
                "sale_price": float(product["retail_price"]),
                "status": status,
            }
        )

    return orders, order_items


def get_spanner_database(
    project_id: str | None = None,
    instance_id: str | None = None,
    database_id: str | None = None,
) -> Any:
    """Returns a cached google-cloud-spanner Database handle."""
    # pylint: disable=import-outside-toplevel
    from google.cloud import spanner

    proj = project_id or os.getenv("GCP_PROJECT_ID", "")
    inst = instance_id or os.getenv(
        "SPANNER_INSTANCE_ID", "asla-spanner-instance"
    )
    db = database_id or os.getenv("SPANNER_DATABASE_ID", "thelook-sec-db")
    cache_key = (proj, inst, db)
    with _SPANNER_DB_CACHE_LOCK:
        if cache_key not in _SPANNER_DB_CACHE:
            client = spanner.Client(project=proj or None)
            instance = client.instance(inst)
            _SPANNER_DB_CACHE[cache_key] = instance.database(db)
        return _SPANNER_DB_CACHE[cache_key]


def _rows_to_values(
    rows: list[dict[str, Any]], columns: list[str]
) -> list[list[Any]]:
    """Extracts ordered row value lists matching the column order."""
    return [[row[col] for col in columns] for row in rows]


def seed_spanner(
    project_id: str | None = None,
    instance_id: str | None = None,
    database_id: str | None = None,
    clear_alerts: bool = False,
) -> dict[str, int]:
    """Idempotently upserts all seeded TheLook records into Cloud Spanner."""
    database = get_spanner_database(project_id, instance_id, database_id)
    now = datetime.datetime.now(datetime.timezone.utc)
    products = build_seed_products()
    users = build_seed_users(now)
    orders, order_items = build_seed_orders_and_items(users, products, now)

    user_cols = [
        "user_id",
        "first_name",
        "last_name",
        "email",
        "password_hash",
        "loyalty_tier",
        "street_address",
        "city",
        "country",
        "ssn_last4",
        "created_at",
        "updated_at",
    ]
    product_cols = [
        "product_id",
        "name",
        "category",
        "brand",
        "retail_price",
        "department",
        "sku",
    ]
    order_cols = [
        "order_id",
        "user_id",
        "status",
        "order_total",
        "shipping_address",
        "created_at",
        "delivered_at",
    ]
    item_cols = [
        "order_item_id",
        "order_id",
        "product_id",
        "user_id",
        "sale_price",
        "status",
    ]

    with database.batch() as batch:
        batch.insert_or_update(
            table="users",
            columns=user_cols,
            values=_rows_to_values(users, user_cols),
        )
        batch.insert_or_update(
            table="products",
            columns=product_cols,
            values=_rows_to_values(products, product_cols),
        )
        batch.insert_or_update(
            table="orders",
            columns=order_cols,
            values=_rows_to_values(orders, order_cols),
        )
        batch.insert_or_update(
            table="order_items",
            columns=item_cols,
            values=_rows_to_values(order_items, item_cols),
        )

    if clear_alerts:

        def _delete_alerts(transaction: Any) -> int:
            return transaction.execute_update(
                "DELETE FROM alert_incidents WHERE TRUE"
            )

        database.run_in_transaction(_delete_alerts)

    return {
        "users": len(users),
        "products": len(products),
        "orders": len(orders),
        "order_items": len(order_items),
    }


def reset_demo_data(
    project_id: str | None = None,
    instance_id: str | None = None,
    database_id: str | None = None,
) -> dict[str, int]:
    """Restores all seeded Cloud Spanner rows and clears alert_incidents."""
    return seed_spanner(
        project_id=project_id,
        instance_id=instance_id,
        database_id=database_id,
        clear_alerts=True,
    )
