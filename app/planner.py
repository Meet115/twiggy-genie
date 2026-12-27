"""Meal Compass: exhaustive, read-only constraint solver over the seeded catalogue.
No model can override profile safety. Near misses are suggestions, never cart edits.
"""
import re

from app.commerce import compute_eta_minutes, _serialize_dish
from app.config import TAX_RATE, DELIVERY_FEE_INR
from app.db import get_db
from app.guardrails import check_diet_violation, check_allergen_violation


def plan_meal(user, quantity=1, max_total=None, max_eta_minutes=None, cuisine=None,
              dish_query=None, restaurant_query=None, min_spice=None, max_spice=None,
              veg_only=False, jain_only=False, exclude_allergens=None, limit=5, prefer_savoury=False):
    with get_db() as conn:
        rows = conn.execute('''SELECT d.*, r.name AS restaurant_name, r.cuisine, r.lat, r.lng,
            r.rating AS restaurant_rating, r.is_open FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
            WHERE lower(r.city)=lower(?)''', (user['city'],)).fetchall()
    allergens = list(user['allergens']) + list(exclude_allergens or [])
    counts = {k: 0 for k in ('closed', 'diet', 'allergen', 'restaurant', 'cuisine', 'dish', 'spice', 'budget', 'eta')}
    exact, near, substitutes = [], [], []
    for row in rows:
        d = _serialize_dish(row)
        hard = []
        if not row['is_open']: hard.append('closed')
        if check_diet_violation(user['diet'], d) or (veg_only and d['veg_type'] != 'veg') or (jain_only and check_diet_violation('jain', d)): hard.append('diet')
        if check_allergen_violation(allergens, d): hard.append('allergen')
        if restaurant_query and restaurant_query.lower() not in (row['restaurant_name'].lower(), d['restaurant_id'].lower()) and restaurant_query.lower() not in row['restaurant_name'].lower(): hard.append('restaurant')
        if cuisine and cuisine.lower() != row['cuisine'].lower(): hard.append('cuisine')
        if dish_query and dish_query.lower() not in d['name'].lower(): hard.append('dish')
        if (min_spice is not None and d['spice_level'] < min_spice) or (max_spice is not None and d['spice_level'] > max_spice): hard.append('spice')
        subtotal = round(d['price'] * quantity, 2)
        total = round(subtotal + round(subtotal * TAX_RATE, 2) + DELIVERY_FEE_INR, 2)
        eta, distance, travel = compute_eta_minutes(max(10, d['prep_minutes']), user['lat'], user['lng'], row['lat'], row['lng'])
        soft = []
        if max_total is not None and total > max_total: soft.append('budget')
        if max_eta_minutes is not None and eta > max_eta_minutes: soft.append('eta')
        for reason in hard + soft: counts[reason] += 1
        if hard and (not dish_query or set(hard) - {"dish", "cuisine"}): continue
        option = {**d, 'restaurant_name': row['restaurant_name'], 'cuisine': row['cuisine'], 'quantity': quantity,
                  'subtotal': subtotal, 'tax': round(subtotal*TAX_RATE,2), 'delivery_fee': DELIVERY_FEE_INR,
                  'total': total, 'eta_minutes': eta, 'travel_minutes': travel, 'distance_km': distance,
                  'budget_delta': round(max(0, total-max_total),2) if max_total is not None else 0,
                  'eta_delta': max(0, eta-max_eta_minutes) if max_eta_minutes is not None else 0,
                  'relaxes': soft, 'within_profile_budget': total <= user['budget']}
        if hard:
            # The only permitted fallback changes the requested dish/cuisine, never safety,
            # restaurant, price, ETA, or spice. Suggestions remain read-only.
            if not soft and 'dish' in hard:
                substitutes.append({**option, 'relaxes': hard})
        elif not soft: exact.append(option)
        elif len(soft)==1: near.append(option)
    # Default budget is a preference for every portion count. If no eligible
    # option fits, show the closest-priced option and let the user decide.
    # Explicit caps remain hard filters, and Decision Board objectives are unchanged.
    exact.sort(key=lambda x: (prefer_savoury and x['cuisine'] == 'Desserts',
                              not x['within_profile_budget'] if max_total is None else False,
                              x['total'] if max_total is None and not x['within_profile_budget'] else 0,
                              -x['rating'], x['total'], x['eta_minutes'], x['id']))
    near.sort(key=lambda x: (x['budget_delta'] if x['relaxes']==['budget'] else x['eta_delta'], x['total'], x['id']))
    alternatives = [next((x for x in near if x['relaxes']==[reason]), None) for reason in ('budget','eta')]
    def decision_board(options):
        board = []
        for label, key in [('Lowest total', lambda x: (x['total'], x['eta_minutes'], x['id'])),
                           ('Fastest delivery', lambda x: (x['eta_minutes'], x['total'], x['id'])),
                           ('Highest rated', lambda x: (-x['rating'], x['total'], x['id']))]:
            if not options: break
            best = min(options, key=key)
            existing = next((item for item in board if item['id'] == best['id']), None)
            if existing: existing['decision_labels'].append(label)
            else: board.append({**best, 'decision_labels': [label]})
        return board
    # Prefer substitutes sharing meaningful requested ingredients (e.g. paneer),
    # not unrelated cheap snacks. Fall back to broad options only if no overlap exists.
    if substitutes and dish_query:
        ignored = {'regular', 'large', 'special', 'combo', 'food', 'dish', 'meal', 'veg', 'vegetarian'}
        def words(value):
            return set(re.findall(r"[a-z]+", value.lower())) - ignored
        requested = words(dish_query)
        best_overlap = max(len(requested & words(x['name'])) for x in substitutes)
        if best_overlap:
            substitutes = [x for x in substitutes if len(requested & words(x['name'])) == best_overlap]
    return {'decision_choices': decision_board(exact),
            'substitute_options': decision_board(substitutes) if not exact and not near else [],
            'ok': True, 'scanned': len(rows), 'matching_count': len(exact), 'exclusion_counts': counts,
            'options': exact[:limit], 'near_misses': [x for x in alternatives if x],
            'safety_note': 'Catalogue allergen tags only; cross-contact is not assessed. Counts can overlap. Alternatives require explicit constraint changes.'}
