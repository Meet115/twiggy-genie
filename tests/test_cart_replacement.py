"""Regression: replacement is explicit, atomic, safe, and not checkout consent."""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH'] = str(Path(tmp) / 'replacement.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC'] = '1'
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        def account():
            token = c.post('/api/eval/token',json={'diet':'veg','city':'Bengaluru','allergens':['peanut'],'budget':500}).json()['token']
            return {'Authorization':'Bearer '+token}
        h = account()
        def chat(text):
            res = c.post('/api/chat',headers=h,json={'message':text}); res.raise_for_status(); return res.json()
        def call(name,args):
            r = c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}}).json()
            return r['result']['structuredContent']
        def orders(): return c.get('/api/orders',headers=h).json()['orders']
        initial = chat('order something spicy under 300 that arrives in 30 minutes, no peanuts')
        old = initial['cart']; cid = next(t['result']['confirmation_id'] for t in initial['tool_calls'] if t['tool']=='preview_order')
        offer = chat('get me a light jain lunch under the same budget and delivery time')
        assert offer['meta']['cart_replacement'] and 'Rice' in offer['reply'], offer['reply']
        assert offer['cart']['cart_revision'] == old['cart_revision'] and not orders()
        kept = chat(offer['meta']['cart_replacement']['keep'])
        assert kept['cart']['cart_revision'] == old['cart_revision']
        offer2 = chat('get me a light jain lunch under the same budget and delivery time')
        stale = chat(offer['meta']['cart_replacement']['replace'])
        assert 'no longer active' in stale['reply'] and stale['cart']['cart_revision'] == old['cart_revision']
        assert not call('place_order',{'confirmation_id':cid})['ok']
        replaced = chat('order it')
        assert replaced['meta']['requires_confirmation'] and not replaced['meta']['order_placed'] and not orders()
        assert replaced['cart']['cart_revision'] != old['cart_revision']
        assert replaced['cart']['total'] <= 300 and replaced['cart']['eta_minutes'] <= 30
        assert all(i['jain_friendly'] and i['veg_type']=='veg' and 'peanut' not in i['allergens'] for i in replaced['cart']['items'])
        assert chat('yes')['meta']['order_placed'] and len(orders()) == 1
        # Concurrent cart edit after offer: never erase a changed cart.
        h = account(); initial=chat('order something spicy under 300 that arrives in 30 minutes, no peanuts')
        offer=chat('get me a light jain lunch under the same budget and delivery time')
        updated=call('update_cart_item',{'dish_id':initial['cart']['items'][0]['dish_id'],'quantity':2})
        assert updated['ok']
        blocked=chat(offer['meta']['cart_replacement']['replace'])
        assert 'Cart changed' in blocked['reply'] and blocked['cart']['cart_revision']==updated['cart']['cart_revision'] and not orders()
        # A valid revision does not authorize an unsafe or over-budget dish.
        before=call('view_cart',{})
        bad=call('add_to_cart',{'dish_id':before['items'][0]['dish_id'],'quantity':1,'replace_cart_revision':before['cart_revision'],'max_total':1})
        assert not bad['ok'] and call('view_cart',{})['cart_revision']==before['cart_revision']
        print('PASS explicit replacement, keep cart, stale button, old confirmation, two-turn preview, safe meal, changed-cart protection and failed replacement leaves cart intact')
