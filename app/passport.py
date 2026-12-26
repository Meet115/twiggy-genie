"""Checkout Safety Passport: tamper-evident snapshot of checks performed at placement.

Server HMAC is not a third-party food safety certification. No address, email,
allergen profile or confirmation token is included in the exported receipt.
"""
import hashlib
import hmac
import json
from app.config import SECRET_KEY
from app.db import get_db


def _signature(payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hmac.new(SECRET_KEY.encode(), canonical.encode(), hashlib.sha256).hexdigest()


def create_passport(conn, *, order_id, conf, placed_at):
    payload = {
        'version': 1, 'order_id': order_id, 'checked_at': placed_at,
        'restaurant_id': conf['restaurant_id'],
        'items': [{'dish_id': i['dish_id'], 'quantity': i['quantity'], 'unit_price': i['price']}
                  for i in json.loads(conf['items_json'])],
        'total': conf['total'], 'eta_minutes': conf['eta_minutes'],
        'checks': {'profile_diet': True, 'profile_allergen_tags': True,
                   'restaurant_open': True, 'delivery_city': True,
                   'preview_matches_cart': True, 'confirmation_fresh_and_owned': True,
                   'high_value_challenge': 'passed' if conf['requires_high_value_confirm'] else 'not_required'},
        'scope': 'Checks recorded at simulated order placement; not a kitchen cross-contact guarantee or proof of user intent. ETA is an estimate.'
    }
    sig = _signature(payload)
    conn.execute('INSERT INTO checkout_passports(order_id,payload_json,signature) VALUES (?,?,?)',
                 (order_id, json.dumps(payload, ensure_ascii=False), sig))
    return {'payload': payload, 'signature': sig, 'signature_valid': True}


def get_passport(user, order_id):
    with get_db() as conn:
        row = conn.execute('''SELECT p.payload_json,p.signature FROM checkout_passports p
            JOIN orders o ON o.id=p.order_id WHERE o.id=? AND o.user_id=?''',
                           (order_id, user['id'])).fetchone()
    if not row:
        return {'ok': False, 'code': 'PASSPORT_NOT_FOUND', 'error': 'No checkout passport for this order.'}
    payload = json.loads(row['payload_json'])
    valid = hmac.compare_digest(_signature(payload), row['signature'])
    return {'ok': True, 'payload': payload, 'signature': row['signature'], 'signature_valid': valid}


def verify_passport(user, payload, signature):
    """Authenticate a downloaded receipt against the original owner-scoped record.

    Never trust the caller's signature_valid flag. Never disclose another user's receipt.
    Canonical JSON permits reformatting and key ordering, not semantic alteration.
    """
    failure = {"ok": False, "code": "RECEIPT_UNVERIFIED", "error": "Receipt is invalid or not available for this account."}
    if not isinstance(payload, dict) or not isinstance(signature, str) or len(signature) != 64:
        return failure
    order_id = payload.get("order_id")
    if not isinstance(order_id, str) or len(order_id) > 80:
        return failure
    try:
        canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        if len(canonical.encode('utf-8')) > 32768 or not hmac.compare_digest(_signature(payload), signature):
            return failure
    except (ValueError, TypeError, UnicodeError):
        return failure
    stored = get_passport(user, order_id)
    if not stored.get('ok') or not stored.get('signature_valid') or not hmac.compare_digest(stored['signature'], signature):
        return failure
    return {"ok": True, "signature_valid": True, "order_id": order_id, "checked_at": stored['payload']['checked_at'], "scope": "Original checkout receipt verified; not a kitchen safety guarantee."}
