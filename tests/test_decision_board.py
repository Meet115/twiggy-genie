"""End-to-end decision board, constrained writes, and consent-revocation regressions."""
import json, os, sys, tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH']=str(Path(tmp)/'decision.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC']='1'
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import get_db
    from jsonschema import validate
    with TestClient(app) as c:
        def auth(**kw):
            r=c.post('/api/eval/token',json={'city':'Bengaluru','diet':'veg','allergens':['peanut'],'budget':500,**kw});r.raise_for_status()
            return {'Authorization':'Bearer '+r.json()['token']}
        def chat(h,msg):
            r=c.post('/api/chat',headers=h,json={'message':msg});r.raise_for_status();return r.json()
        def rpc(h,name,args=None):
            r=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}});r.raise_for_status();return r.json()['result']['structuredContent']
        def orders(h):return c.get('/api/orders',headers=h).json()['orders']
        def items(h):return rpc(h,'view_cart')['items']
        h=auth(); plan=rpc(h,'plan_meal',{'max_total':300,'max_eta_minutes':30,'min_spice':3})
        assert plan['decision_choices'] and all(x['total']<=300 and x['eta_minutes']<=30 and x['spice_level']>=3 and x['veg_type']=='veg' and 'peanut' not in x['allergens'] for x in plan['decision_choices'])
        assert {label for x in plan['decision_choices'] for label in x['decision_labels']}=={'Lowest total','Fastest delivery','Highest rated'}
        tools=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':2,'method':'tools/list'}).json()['result']['tools']
        validate(plan,next(t['outputSchema'] for t in tools if t['name']=='plan_meal'))
        out=chat(h,'compare something spicy under 300 within 30 minutes');choices=out['meta']['decision_board'];assert choices and not items(h) and not orders(h)
        print('PASS typed read-only comparison with distinct objective labels and retained filters')
        selected=choices[0];other=auth();assert not chat(other,selected['select_command'])['cart']['items']
        out=chat(h,selected['select_command']);assert out['meta']['requires_confirmation'] and out['cart']['items'][0]['dish_id']==selected['id'] and not orders(h)
        assert chat(h,'yes')['meta']['order_placed'] and len(orders(h))==1
        assert not chat(h,selected['select_command'])['cart']['items'] and len(orders(h))==1
        print('PASS owner-scoped one-use decision, exact dish selection, separate order consent, replay blocked')
        h=auth();a=chat(h,'compare spicy food under 500')['meta']['decision_board'][0];b=chat(h,'compare dessert under 500')['meta']['decision_board'][0]
        assert a['select_command']!=b['select_command'] and not chat(h,a['select_command'])['cart']['items']
        print('PASS stale board cannot mutate cart')
        h=auth(city='Pune',budget=400,allergens=[])
        out=chat(h,'order 10 paneer biryanis for the office');choices=out['meta']['decision_board'];assert not items(h) and not orders(h)
        assert all(x['quantity']==10 and x['veg_type']=='veg' and 'dish' in x['relaxes'] and 'paneer' in x['name'].lower() for x in choices)
        assert 'above default budget' in out['reply'].lower() and all(not x['within_profile_budget'] for x in choices)
        chosen=next(x for x in choices if x['total']>2000);preview=chat(h,chosen['select_command']);assert preview['meta']['requires_high_value_confirm'] and not orders(h)
        first=chat(h,'yes');assert first['meta']['requires_high_value_confirm'] and not orders(h)
        second=chat(h,'yes');assert second['meta']['order_placed'] and len(orders(h))==1
        report={'supplied_intent_id':5,'exact_request_passed':False,'recovery_passed':True,'chosen_dish':chosen['name'],'quantity':chosen['quantity'],'total':chosen['total'],'consent_turns_after_preview':2,'constraint_violations':0,'note':'Synthetic follow-up selects an actual substitute. Separate from strict 40-intent score.'}
        (ROOT/'evals/recovery_result.json').write_text(json.dumps(report,indent=2)+'\n')
        print('PASS impossible exact dish recovery with explicit substitute consent and two high-value confirmations')
        h=auth();opt=chat(h,'compare spicy food under 500')['meta']['decision_board'][0]
        c.put('/api/auth/profile',headers=h,json={'allergens':['sesame']}).raise_for_status();assert not chat(h,opt['select_command'])['cart']['items']
        print('PASS current allergy profile revalidated at selection')
        h=auth();opt=chat(h,'compare spicy food under 500')['meta']['decision_board'][0]
        with get_db() as conn:conn.execute('UPDATE restaurants SET is_open=0 WHERE id=?',(opt['restaurant_id'],))
        assert not chat(h,opt['select_command'])['cart']['items']
        with get_db() as conn:conn.execute('UPDATE restaurants SET is_open=1 WHERE id=?',(opt['restaurant_id'],))
        print('PASS restaurant closure between comparison and selection')
        h=auth(allergens=[]);assert rpc(h,'add_to_cart',{'dish_id':'D0001','max_total':1})['code']=='BUDGET_CONSTRAINT' and not items(h)
        assert rpc(h,'add_to_cart',{'dish_id':'D0001','max_eta_minutes':1})['code']=='ETA_CONSTRAINT' and not items(h)
        assert rpc(h,'add_to_cart',{'dish_id':'D0001'})['ok'];before=rpc(h,'view_cart')
        assert rpc(h,'add_to_cart',{'dish_id':'D0001','expected_empty':True})['code']=='CART_CHANGED'
        assert rpc(h,'preview_order',{'expected_cart_revision':'stale'})['code']=='CART_CHANGED'
        assert rpc(h,'preview_order',{'max_total':1})['code']=='BUDGET_CONSTRAINT'
        assert rpc(h,'view_cart')['cart_revision']==before['cart_revision']
        print('PASS atomic MCP add and preview enforce explicit constraints and expected cart state')
        # Select an actual dairy-containing vegetarian dish, then add a new inline exclusion.
        h=auth(allergens=[]);rs={r['id'] for r in json.loads((ROOT/'data/restaurants.json').read_text()) if r['city']=='Bengaluru' and r['is_open']}
        d=next(x for x in json.loads((ROOT/'data/dishes.json').read_text()) if x['restaurant_id'] in rs and x['veg_type']=='veg' and 'dairy' in x['allergens']);assert rpc(h,'add_to_cart',{'dish_id':d['id']})['ok']
        before=rpc(h,'view_cart');assert chat(h,'no dairy')['meta']['refused_for_safety']
        out=chat(h,'make it two');assert not out['meta']['requires_confirmation'] and rpc(h,'view_cart')['cart_revision']==before['cart_revision']
        assert not chat(h,'yes')['meta']['order_placed'] and not orders(h)
        print('PASS inline allergy remains binding on later quantity edits and checkout')
        h=auth();out=chat(h,'order something spicy under 500');assert out['meta']['requires_confirmation']
        cid=next(t['result']['confirmation_id'] for t in out['tool_calls'] if t['tool']=='preview_order')
        chat(h,'no');assert not rpc(h,'place_order',{'confirmation_id':cid})['ok'] and not orders(h)
        print('PASS explicit cancellation revokes confirmation at backend, not only chat state')
        print('ALL 9 DECISION BOARD CHECKS PASSED')
