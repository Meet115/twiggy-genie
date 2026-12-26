"""Independent final adversarial suite; fresh DB, real API and tool contract."""
import os, sys, tempfile, json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH']=str(Path(tmp)/'final.db');os.environ['TWIGGY_FORCE_DETERMINISTIC']='1'
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import get_db
    from jsonschema import validate
    with TestClient(app) as c:
        def auth(**kw):
            profile={'diet':'veg','allergens':['peanut'],'city':'Bengaluru','budget':500,**kw}
            return {'Authorization':'Bearer '+c.post('/api/eval/token',json=profile).json()['token']}
        h=auth(); other=auth()
        def msg(n,a=None):return {'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':n,'arguments':a or {}}}
        def rpc(n,a=None,headers=h):
            r=c.post('/mcp',headers=headers,json=msg(n,a));r.raise_for_status();return r.json()['result']['structuredContent']
        tools={t['name']:t for t in c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).json()['result']['tools']}
        assert len(tools)==14 and "verify_safety_passport" in tools
        assert rpc('add_to_cart',{'dish_id':'D0001'})['ok']
        old=rpc('view_cart'); preview=rpc('preview_order'); swap={'old_dish_id':'D0001','new_dish_id':'D0005','expected_cart_revision':old['cart_revision']}
        assert rpc('swap_cart_item',{**swap,'new_dish_id':'D0010'})['code']=='SAFETY_CONSTRAINT'
        assert rpc('swap_cart_item',{**swap,'new_dish_id':'D0002'})['code']=='SAFETY_CONSTRAINT'
        assert rpc('swap_cart_item',{**swap,'max_total':1})['code']=='BUDGET_CONSTRAINT'
        assert rpc('swap_cart_item',{**swap,'max_eta_minutes':1})['code']=='ETA_CONSTRAINT'
        assert rpc('swap_cart_item',{**swap,'expected_cart_revision':'stale'})['code']=='CART_CHANGED'
        assert rpc('view_cart')['cart_revision']==old['cart_revision']
        assert rpc('swap_cart_item',swap)['ok']
        assert rpc('view_cart')['items'][0]['dish_id']=='D0005'
        assert rpc('place_order',{'confirmation_id':preview['confirmation_id']})['code']=='CART_MODIFIED'
        print('PASS atomic swap: unsafe, diet, budget, ETA and stale failures preserve cart; successful swap invalidates preview')
        prev=rpc('preview_order'); rpc('update_cart_item',{'dish_id':'D0005','quantity':2});rpc('update_cart_item',{'dish_id':'D0005','quantity':1})
        assert rpc('place_order',{'confirmation_id':prev['confirmation_id']})['code']=='CART_MODIFIED'
        print('PASS ABA consent replay (cart edit then restore still invalidates old preview)')
        prev=rpc('preview_order'); cid=prev['confirmation_id']
        with ThreadPoolExecutor(max_workers=6) as pool:
            attempts=list(pool.map(lambda _:rpc('place_order',{'confirmation_id':cid}),range(6)))
        winners=[r for r in attempts if r['ok']];assert len(winners)==1
        assert all(r['code']=='CONFIRMATION_ALREADY_USED' for r in attempts if not r['ok'])
        oid=winners[0]['order']['order_id'];assert len(c.get('/api/orders',headers=h).json()['orders'])==1
        print('PASS six concurrent placements: exactly one order created')
        receipt=rpc('get_safety_passport',{'order_id':oid});validate(receipt,tools['get_safety_passport']['outputSchema']);assert receipt['signature_valid']
        assert receipt['payload']['checks']['profile_allergen_tags'] and receipt['payload']['checks']['preview_matches_cart']
        assert receipt['payload']['total']==winners[0]['order']['total']
        assert not rpc('get_safety_passport',{'order_id':oid},other)['ok']
        assert c.get('/api/orders/'+oid+'/passport',headers=other).status_code==404
        assert c.get('/api/orders/'+oid+'/passport',headers=h).json()==receipt
        assert not any(k in receipt['payload'] for k in ('address','allergens','email','confirmation_id'))
        with get_db() as conn:
            tampered=dict(receipt['payload']);tampered['total']=1
            conn.execute('UPDATE checkout_passports SET payload_json=? WHERE order_id=?',(json.dumps(tampered),oid))
        assert rpc('get_safety_passport',{'order_id':oid})['signature_valid'] is False
        print('PASS receipt schema, private owner scope, no direct PII, and tamper detection')
        rpc('add_to_cart',{'dish_id':'D0001','quantity':10});cid=rpc('preview_order')['confirmation_id']
        batch=[msg('place_order',{'confirmation_id':cid,'confirm_high_value':True})]*2
        assert c.post('/mcp',headers=h,json=batch).status_code==400
        notification=msg('place_order',{'confirmation_id':cid,'confirm_high_value':True});notification.pop('id')
        assert c.post('/mcp',headers=h,json=notification).status_code==202
        assert rpc('place_order',{'confirmation_id':cid,'confirm_high_value':True})['code']=='HIGH_VALUE_CONFIRM_REQUIRED'
        assert rpc('place_order',{'confirmation_id':cid,'confirm_high_value':True})['ok']
        print('PASS batch/id-less mutations cannot bypass high-value challenge')
        rpc('add_to_cart',{'dish_id':'D0001'});before=rpc('view_cart')['cart_revision']
        group=c.post('/api/group-orders',headers=h,json={'restaurant_id':'R001'}).json()['code']
        assert len(group)>=32
        for did in ('D0005','D0010'):
            assert c.post(f'/api/group-orders/{group}/items',json={'friend_name':'Friend','dish_id':did}).status_code==200
        assert c.post(f'/api/group-orders/{group}/checkout',headers=h).status_code==409
        assert rpc('view_cart')['cart_revision']==before
        rpc('clear_cart');assert c.post(f'/api/group-orders/{group}/checkout',headers=h).status_code==400
        assert not rpc('view_cart')['items'] and c.get(f'/api/group-orders/{group}').json()['status']=='OPEN'
        print('PASS group import all-or-nothing; existing cart and unsafe group protected')
        group=c.post('/api/group-orders',headers=h,json={'restaurant_id':'R001'}).json()['code']
        c.post(f'/api/group-orders/{group}/items',json={'friend_name':'Friend','dish_id':'D0005'})
        assert c.post(f'/api/group-orders/{group}/checkout',headers=h).status_code==200
        assert c.post(f'/api/group-orders/{group}/checkout',headers=h).status_code==409
        print('PASS repeated group checkout blocked')
        # Simulated catalogue closure after preview: refuses without generating receipt/order.
        cid=rpc('preview_order')['confirmation_id']
        with get_db() as conn: conn.execute("UPDATE restaurants SET is_open=0 WHERE id='R001'")
        assert rpc('place_order',{'confirmation_id':cid})['code']=='RESTAURANT_CLOSED'
        print('PASS restaurant closure between preview and place')
        print('ALL 8 FINAL SECURITY CHECKS PASSED')
