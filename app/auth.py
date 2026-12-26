"""Authentication: PBKDF2-SHA256 password hashing and HS256 JWT bearer tokens."""
import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import Header, HTTPException, status

from app.config import (
    CITY_COORDS,
    DEFAULT_CITY_ADDRESS,
    SECRET_KEY,
    TOKEN_EXPIRE_HOURS,
    VALID_DIETS,
)
from app.db import get_db


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256$120000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iters, salt_hex, dk_hex = stored_hash.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_access_token(user_id: str, email: str, expires_hours: int = TOKEN_EXPIRE_HOURS) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "email": email,
        "iat": now,
        "exp": now + expires_hours * 3600,
        "jti": uuid.uuid4().hex[:12],
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(SECRET_KEY.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> Dict[str, Any]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Invalid token format")
        h_b64, p_b64, s_b64 = parts
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected_sig = hmac.new(SECRET_KEY.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(s_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValueError("Invalid signature")
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        if payload.get("exp", 0) < time.time():
            raise ValueError("Token expired")
        with get_db() as conn:
            if conn.execute("SELECT 1 FROM revoked_tokens WHERE token_id=?", (payload.get("jti"),)).fetchone():
                raise ValueError("Token revoked")
        return payload
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired bearer token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def revoke_access_token(token: str) -> None:
    """Revoke only the presented signed token; other sessions remain valid."""
    payload = decode_access_token(token)
    with get_db() as conn:
        conn.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (time.time(),))
        conn.execute("INSERT OR IGNORE INTO revoked_tokens(token_id, expires_at) VALUES (?, ?)", (payload["jti"], payload["exp"]))


def serialize_user(row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "diet": row["diet"],
        "allergens": json.loads(row["allergens"] or "[]"),
        "city": row["city"],
        "address": row["address"],
        "lat": row["lat"],
        "lng": row["lng"],
        "budget": row["budget"],
        "is_eval": bool(row["is_eval"]),
        "created_at": row["created_at"],
    }


def normalize_city(city: str) -> str:
    c = (city or "Bengaluru").strip()
    lower = c.lower()
    mapping = {
        "bangalore": "Bengaluru",
        "bengaluru": "Bengaluru",
        "mumbai": "Mumbai",
        "bombay": "Mumbai",
        "delhi": "Delhi",
        "new delhi": "Delhi",
        "hyderabad": "Hyderabad",
        "chennai": "Chennai",
        "madras": "Chennai",
        "pune": "Pune",
    }
    return mapping.get(lower, c.title())


def create_user(
    email: str,
    password: str,
    name: str = "Twiggy User",
    diet: str = "veg",
    allergens: Optional[list] = None,
    city: str = "Bengaluru",
    address: Optional[str] = None,
    budget: float = 500.0,
    is_eval: bool = False,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
) -> Dict[str, Any]:
    diet_clean = (diet or "veg").strip().lower()
    if diet_clean not in VALID_DIETS:
        raise ValueError(f"Invalid diet '{diet}'. Must be one of {sorted(VALID_DIETS)}.")

    city_clean = normalize_city(city)
    if city_clean.lower() not in CITY_COORDS:
        raise ValueError("Unsupported city. Choose one of the six catalogue cities.")
    coords = (lat, lng) if lat is not None and lng is not None else CITY_COORDS[city_clean.lower()]
    addr_clean = (address or DEFAULT_CITY_ADDRESS.get(city_clean.lower(), f"Central {city_clean}")).strip()
    allergens_clean = [str(a).strip().lower() for a in (allergens or []) if str(a).strip()]
    uid = f"U_{uuid.uuid4().hex[:10]}"
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_db() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email.lower().strip(),)).fetchone()
        if existing:
            raise ValueError("Email is already registered.")
        conn.execute(
            """INSERT INTO users
               (id, email, name, password_hash, diet, allergens, city, address, lat, lng, budget, is_eval, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uid,
                email.lower().strip(),
                name.strip() or "Twiggy User",
                hash_password(password),
                diet_clean,
                json.dumps(allergens_clean),
                city_clean,
                addr_clean,
                coords[0],
                coords[1],
                float(budget),
                1 if is_eval else 0,
                now_iso,
            ),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return serialize_user(row)


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return serialize_user(row) if row else None


def extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization: Bearer <token> header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header must use Bearer scheme.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1]


def get_current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    token = extract_bearer_token(authorization)
    payload = decode_access_token(token)
    user = get_user_by_id(payload.get("sub", ""))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found for bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
