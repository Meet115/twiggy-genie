"""SQLite database layer with WAL mode, clean normalized schema, and dataset seeding."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import DATA_DIR, DB_PATH

_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    diet TEXT NOT NULL DEFAULT 'veg' CHECK(diet IN ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens TEXT NOT NULL DEFAULT '[]',
    city TEXT NOT NULL DEFAULT 'Bengaluru',
    address TEXT NOT NULL DEFAULT 'MG Road, Bengaluru',
    lat REAL NOT NULL DEFAULT 12.9716,
    lng REAL NOT NULL DEFAULT 77.5946,
    budget REAL NOT NULL DEFAULT 500.0,
    is_eval INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revoked_tokens (token_id TEXT PRIMARY KEY, expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_revoked_expiry ON revoked_tokens(expires_at);

CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    description TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    rating REAL NOT NULL,
    open_hours TEXT NOT NULL,
    is_open INTEGER NOT NULL,
    price_band INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_restaurants_city ON restaurants(city);
CREATE INDEX IF NOT EXISTS idx_restaurants_cuisine ON restaurants(cuisine);

CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    veg_type TEXT NOT NULL CHECK(veg_type IN ('veg', 'egg', 'nonveg')),
    jain_friendly INTEGER NOT NULL,
    spice_level INTEGER NOT NULL,
    allergens TEXT NOT NULL DEFAULT '[]',
    price REAL NOT NULL,
    prep_minutes INTEGER NOT NULL,
    rating REAL NOT NULL,
    FOREIGN KEY (restaurant_id) REFERENCES restaurants(id)
);

CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
CREATE INDEX IF NOT EXISTS idx_dishes_veg ON dishes(veg_type);

CREATE TABLE IF NOT EXISTS cart_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    dish_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    notes TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    UNIQUE(user_id, dish_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (restaurant_id) REFERENCES restaurants(id),
    FOREIGN KEY (dish_id) REFERENCES dishes(id)
);

CREATE INDEX IF NOT EXISTS idx_cart_user ON cart_items(user_id);

CREATE TABLE IF NOT EXISTS order_confirmations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    cart_hash TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal REAL NOT NULL,
    tax REAL NOT NULL,
    delivery_fee REAL NOT NULL,
    total REAL NOT NULL,
    eta_minutes INTEGER NOT NULL,
    delivery_address TEXT NOT NULL,
    requires_high_value_confirm INTEGER NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    restaurant_name TEXT NOT NULL,
    confirmation_id TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal REAL NOT NULL,
    tax REAL NOT NULL,
    delivery_fee REAL NOT NULL,
    total REAL NOT NULL,
    eta_minutes INTEGER NOT NULL,
    delivery_address TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
    status_history_json TEXT NOT NULL,
    placed_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (restaurant_id) REFERENCES restaurants(id)
);

CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);

CREATE TABLE IF NOT EXISTS checkout_passports (
    order_id TEXT PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
    payload_json TEXT NOT NULL,
    signature TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    messages_json TEXT NOT NULL DEFAULT '[]',
    state_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS group_orders (
    code TEXT PRIMARY KEY,
    host_user_id TEXT NOT NULL,
    restaurant_id TEXT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'LOCKED', 'ORDERED')),
    items_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    FOREIGN KEY (host_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guardrail_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def init_db(seed: bool = True) -> None:
    """Create schema and seed restaurants + dishes from dataset JSON files."""
    with get_db() as conn:
        conn.executescript(SCHEMA_SQL)
        if "high_value_challenged" not in {r[1] for r in conn.execute("PRAGMA table_info(order_confirmations)")}:
            conn.execute("ALTER TABLE order_confirmations ADD COLUMN high_value_challenged INTEGER NOT NULL DEFAULT 0")
        if "cart_invalidated" not in {r[1] for r in conn.execute("PRAGMA table_info(order_confirmations)")}:
            conn.execute("ALTER TABLE order_confirmations ADD COLUMN cart_invalidated INTEGER NOT NULL DEFAULT 0")
        if "profile_invalidated" not in {r[1] for r in conn.execute("PRAGMA table_info(order_confirmations)")}:
            conn.execute("ALTER TABLE order_confirmations ADD COLUMN profile_invalidated INTEGER NOT NULL DEFAULT 0")
        # Invalidate consent even if a safety or delivery profile change is later reverted.
        conn.execute("""CREATE TRIGGER IF NOT EXISTS invalidate_preview_profile
            AFTER UPDATE OF diet,allergens,city,address,lat,lng,budget ON users
            WHEN OLD.diet IS NOT NEW.diet OR OLD.allergens IS NOT NEW.allergens
            OR OLD.city IS NOT NEW.city OR OLD.address IS NOT NEW.address
            OR OLD.lat IS NOT NEW.lat OR OLD.lng IS NOT NEW.lng OR OLD.budget IS NOT NEW.budget
            BEGIN UPDATE order_confirmations SET profile_invalidated=1
            WHERE user_id=NEW.id AND used=0; END""")
        # Any cart mutation invalidates previous consent, even if later restored to identical contents.
        for action, ref in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_preview_{action.lower()}
                AFTER {action} ON cart_items BEGIN
                UPDATE order_confirmations SET cart_invalidated=1 WHERE user_id={ref}.user_id AND used=0;
                END""")
        if seed:
            rest_count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
            if rest_count == 0:
                _seed_catalog(conn, DATA_DIR)


def _seed_catalog(conn: sqlite3.Connection, data_dir: Path) -> None:
    restaurants_path = data_dir / "restaurants.json"
    dishes_path = data_dir / "dishes.json"
    restaurants = json.loads(restaurants_path.read_text(encoding="utf-8"))
    dishes = json.loads(dishes_path.read_text(encoding="utf-8"))

    conn.executemany(
        """INSERT OR IGNORE INTO restaurants
           (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                r["id"],
                r["name"],
                r["city"],
                r["cuisine"],
                r["description"],
                float(r["lat"]),
                float(r["lng"]),
                float(r["rating"]),
                r["open_hours"],
                1 if r["is_open"] else 0,
                int(r["price_band"]),
            )
            for r in restaurants
        ],
    )
    conn.executemany(
        """INSERT OR IGNORE INTO dishes
           (id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, price, prep_minutes, rating)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                d["id"],
                d["restaurant_id"],
                d["name"],
                d["veg_type"],
                1 if d["jain_friendly"] else 0,
                int(d["spice_level"]),
                json.dumps(d.get("allergens", [])),
                float(d["price"]),
                int(d["prep_minutes"]),
                float(d["rating"]),
            )
            for d in dishes
        ],
    )
