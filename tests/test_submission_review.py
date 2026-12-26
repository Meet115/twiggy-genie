"""Regression checks for repeat-order constraint handling (isolated database)."""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH'] = str(Path(tmp)/'review.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC'] = '1'
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import get_db
    with TestClient(app) as c:
        def account():
            r=c.post('/api/eval/token',json={'diet':'veg','allergens':[],'city':'Bengaluru','budget':500});r.raise_for_status()
            return {'Authorization':'Bearer '+r.json()['token']}
        def rpc(h,name,args=None):
            r=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}});r.raise_for_status();return r.json()['result']['structuredContent']
        def chat(h,text):
            r=c.post('/api/chat',headers=h,json={'message':text});r.raise_for_status();return r.json()
        with get_db() as conn:
            dish=conn.execute("SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.city='Bengaluru' AND r.is_open=1 AND d.veg_type='veg' AND d.allergens LIKE '%peanut%' LIMIT 1").fetchone()['id']
        def previous_order():
            h=account();assert rpc(h,'add_to_cart',{'dish_id':dish})['ok']
            p=rpc(h,'preview_order');assert rpc(h,'place_order',{'confirmation_id':p['confirmation_id']})['ok'];return h
        for request in ('repeat last order, no peanuts', 'repeat last order, allergic to sesame', 'my usual under 1', 'my usual within 1 minute'):
            h=previous_order(); result=chat(h,request)
            assert not result['cart']['items'] and not result['meta']['order_placed'] and not result['meta']['requires_confirmation'], (request,result)
            assert len(c.get('/api/orders',headers=h).json()['orders'])==1
            print('PASS: '+request+' leaves cart and order history unchanged')
        h=previous_order(); result=chat(h,'my usual');assert result['cart']['items'] and result['meta']['requires_confirmation'] and not result['meta']['order_placed']
        assert chat(h,'yes')['meta']['order_placed'];print('PASS: compatible usual still previews and waits for yes')
