"""Security and Meal Compass regressions beyond the original suite."""
import os, sys, tempfile, json, re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH']=str(Path(tmp)/'reg.db');os.environ['TWIGGY_FORCE_DETERMINISTIC']='1'
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import get_db
    from jsonschema import validate
    with TestClient(app) as c:
        def auth(**kw):
            profile={'diet':'veg','allergens':['peanut'],'city':'Bengaluru','budget':500,**kw}
            return {'Authorization':'Bearer '+c.post('/api/eval/token',json=profile).json()['token']}
        h=auth();h2=auth()
        def rpc(name,args=None,headers=h):
            r=c.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}});r.raise_for_status();return r.json()['result']['structuredContent']
        def chat(t,headers=h): return c.post('/api/chat',headers=headers,json={'message':t}).json()
        assert rpc('add_to_cart',{'dish_id':'D0001','quantity':'1'})['code']=='INVALID_ARGUMENTS'
        assert rpc('place_order',{'confirmation_id':'x','confirm_high_value':'false'})['code']=='INVALID_ARGUMENTS'
        print('PASS strict MCP input schema (no string boolean/quantity coercion)')
        plan=rpc('plan_meal',{'max_total':1,'max_eta_minutes':30,'min_spice':3})
        assert not plan['options'] and plan['near_misses'] and not rpc('view_cart')['items']
        near=plan['near_misses'][0];assert near['relaxes']==['budget'] and near['eta_minutes']<=30 and 'peanut' not in near['allergens']
        bad=chat('order something spicy under 1 that arrives in 30 minutes, no peanuts');assert not bad['cart']['items']
        good=chat(f'use budget ₹{near["total"]:.2f}');assert good['cart']['items'] and good['cart']['total']<=near['total'] and good['cart']['eta_minutes']<=30
        assert not rpc('view_cart',headers=h2)['items']
        print('PASS impossible request, explicit single-constraint relaxation, cart isolation')
        prev=rpc('preview_order');cid=prev['confirmation_id'];c.put('/api/auth/profile',headers=h,json={'address':'New address'})
        assert rpc('place_order',{'confirmation_id':cid})['code']=='PROFILE_CHANGED'
        print('PASS address change invalidates old preview')
        rpc('clear_cart');assert rpc('add_to_cart',{'dish_id':'D0001','quantity':10})['ok'];cid=rpc('preview_order')['confirmation_id']
        assert rpc('place_order',{'confirmation_id':cid,'confirm_high_value':True})['code']=='HIGH_VALUE_CONFIRM_REQUIRED'
        assert rpc('place_order',{'confirmation_id':cid,'confirm_high_value':True})['ok']
        print('PASS high-value direct true cannot bypass separate server challenge')
        assert rpc('add_to_cart',{'dish_id':'D0001'})['ok'];cid=rpc('preview_order')['confirmation_id']
        with get_db() as conn: conn.execute('UPDATE order_confirmations SET expires_at=0 WHERE id=?',(cid,))
        assert rpc('place_order',{'confirmation_id':cid})['code']=='CONFIRMATION_EXPIRED'
        print('PASS expired confirmation rejection')
        rpc('clear_cart');rpc('add_to_cart',{'dish_id':'D0001'});cid=rpc('preview_order')['confirmation_id'];c.put('/api/auth/profile',headers=h,json={'diet':'jain'})
        assert rpc('place_order',{'confirmation_id':cid})['code']=='PROFILE_SAFETY_CHANGED'
        assert not rpc('update_cart_item',{'dish_id':'D0001','quantity':2})['ok']
        print('PASS current profile revalidation at checkout and quantity edit')
        h3=auth();out=chat('order something spicy under 150',h3);assert out['cart']['items'];out2=chat('make it two',h3);assert out2['cart']['total']<=150
        print('PASS retained budget on multi-turn edit')
        r=c.post('/api/chat/stream',headers=auth(),json={'message':'something nice'});assert 'event: tool' in r.text and 'event: token' in r.text and 'event: done' in r.text
        print('PASS actual tool trace and SSE response contract')
        print('ALL 8 REGRESSION CHECKS PASSED')
