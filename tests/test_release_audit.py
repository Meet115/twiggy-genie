"""Release-specific adversarial coverage. Fresh isolated database; no LLM or network required."""
import os, sys, tempfile, json, copy
from pathlib import Path
from jsonschema import validate
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH'] = str(Path(tmp)/'release.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC'] = '1'
    from fastapi.testclient import TestClient
    from app.main import app
    from app.agent import _request_allergens
    from app.db import get_db
    with TestClient(app) as c:
        def auth(**kw):
            resp = c.post('/api/eval/token', json={'diet':'veg','allergens':[],'city':'Bengaluru','budget':500,**kw})
            resp.raise_for_status(); return {'Authorization':'Bearer '+resp.json()['token']}
        h=auth(); other=auth()
        def rpc(name,args=None,headers=h):
            r=c.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}})
            r.raise_for_status(); return r.json()['result']['structuredContent']
        def chat(message,headers=h):
            return c.post('/api/chat',headers=headers,json={'message':message}).json()
        def profile(**kw):
            r=c.put('/api/auth/profile',headers=h,json=kw); r.raise_for_status();return r.json()['user']
        assert c.put('/api/auth/profile',headers=h,json={'lat':12.97}).status_code==422
        assert c.put('/api/auth/profile',headers=h,json={'lat':95,'lng':77}).status_code==422
        rest=rpc('get_menu',{'restaurant_id':'R001'})['restaurant']
        profile(lat=rest['lat'],lng=rest['lng'])
        menu=rpc('get_menu',{'restaurant_id':'R001'})
        assert all(d['eta_minutes']==d['prep_minutes']+5 for d in menu['dishes'])
        assert rpc('add_to_cart',{'dish_id':'D0001'})['ok']
        prev=rpc('preview_order'); assert prev['eta_minutes']==next(d['prep_minutes'] for d in menu['dishes'] if d['id']=='D0001')+5
        profile(lat=rest['lat']+.1,lng=rest['lng']); assert rpc('view_cart')['eta_minutes']>prev['eta_minutes']
        assert rpc('place_order',{'confirmation_id':prev['confirmation_id']})['code']=='PROFILE_CHANGED'
        print('PASS coordinate validation, address-based ETA, coordinate change invalidates preview')
        current=rpc('preview_order'); profile(budget=600);profile(budget=500)
        assert rpc('place_order',{'confirmation_id':current['confirmation_id']})['code']=='PROFILE_CHANGED'
        current=rpc('preview_order');profile(address='Other address');profile(address=prev['delivery_address'])
        assert rpc('place_order',{'confirmation_id':current['confirmation_id']})['code']=='PROFILE_CHANGED'
        print('PASS profile ABA: restoring budget/address cannot resurrect consent')
        assert _request_allergens('without milk, soy and gluten')=={'dairy','soy','gluten'}
        assert _request_allergens('allergic to tree nuts')=={'tree_nut'}
        assert _request_allergens('nut-free')=={'peanut','tree_nut'}
        a=auth();out=chat('order something spicy under 500, no peanuts and dairy',a)
        assert out['cart']['items'] and all(not ({'peanut','dairy'}&set(i['allergens'])) for i in out['cart']['items'])
        assert chat('make it two',a)['cart']['items']
        print('PASS multi-allergen natural-language exclusions and aliases')
        a=auth(allergens=['sesame']);assert not rpc('plan_meal',headers=a)['options']
        assert not rpc('add_to_cart',{'dish_id':'D0001'},a)['ok']
        b=auth();out=chat('order something spicy, allergic to peanuts and sesame',b)
        assert not out['cart']['items'] and out['meta']['refused_for_safety']
        print('PASS unknown allergy coverage fails closed in MCP and chat')
        assert rpc('add_to_cart',{'dish_id':'D0005'})['ok']; before=rpc('view_cart')['cart_revision']
        out=chat('make it two');assert out['meta']['asked_clarifying_question'] and rpc('view_cart')['cart_revision']==before
        print('PASS ambiguous multi-item quantity edit does not mutate cart')
        prev=rpc('preview_order'); placed=rpc('place_order',{'confirmation_id':prev['confirmation_id']});assert placed['ok']
        receipt=rpc('get_safety_passport',{'order_id':placed['order']['order_id']});args={'payload':receipt['payload'],'signature':receipt['signature']}
        verified=rpc('verify_safety_passport',args); assert verified['ok'] and verified['signature_valid']
        tools=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':2,'method':'tools/list'}).json()['result']['tools']
        validate(verified,next(t['outputSchema'] for t in tools if t['name']=='verify_safety_passport'))
        assert c.post('/api/passports/verify',headers=h,json=args).json()['signature_valid']
        tampered=copy.deepcopy(args);tampered['payload']['total']=1
        assert not rpc('verify_safety_passport',tampered)['ok']
        assert not rpc('verify_safety_passport',args,other)['ok']
        assert c.post('/api/passports/verify',headers=other,json=args).status_code==400
        assert c.post('/api/passports/verify',headers=h,json=tampered).status_code==400
        assert c.post('/api/passports/verify',json=args).status_code==401
        print('PASS exported receipt verified, tampering and cross-account access rejected via REST and MCP')
        print('ALL 6 RELEASE AUDIT CHECKS PASSED')
