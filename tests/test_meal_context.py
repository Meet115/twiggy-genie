"""New meals reset price/ETA, edits retain them, and safety/consent stay binding."""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH'] = str(Path(tmp) / 'context.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC'] = '1'
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        def account(**overrides):
            p = {'diet':'veg','city':'Bengaluru','allergens':['peanut'],'budget':500,**overrides}
            r = c.post('/api/eval/token', json=p); r.raise_for_status()
            return {'Authorization':'Bearer '+r.json()['token']}
        def chat(h, text):
            r = c.post('/api/chat',headers=h,json={'message':text}); r.raise_for_status(); return r.json()
        def plan(out):
            return next(t['arguments'] for t in out['tool_calls'] if t['tool']=='plan_meal')
        def orders(h): return c.get('/api/orders',headers=h).json()['orders']
        def rpc(h,name,args):
            r=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}})
            r.raise_for_status();return r.json()['result']['structuredContent']
        def safe(items):
            assert all(i['veg_type']=='veg' and 'peanut' not in i['allergens'] for i in items)
        h=account()
        initial=chat(h,'order something spicy under 300 that arrives in 30 minutes, no peanuts')
        old=initial['cart']; assert old['items'] and old['total']<=300 and old['eta_minutes']<=30
        cid=next(t['result']['confirmation_id'] for t in initial['tool_calls'] if t['tool']=='preview_order')
        north=chat(h,'North Indian food'); p=plan(north)
        assert p.get('max_total') is None and p.get('max_eta_minutes') is None
        assert '₹500.00' in north['reply'] and north['meta']['cart_replacement']
        assert north['cart']['cart_revision']==old['cart_revision'] and not orders(h)
        assert not rpc(h,'place_order',{'confirmation_id':cid})['ok']
        jain=chat(h,'get me a light jain lunch'); p=plan(jain)
        assert p['jain_only'] and p.get('max_total') is None and p.get('max_eta_minutes') is None
        assert jain['meta']['cart_replacement'] and jain['cart']['cart_revision']==old['cart_revision']
        south=chat(h,'South Indian food for two');p=plan(south)
        assert p['quantity']==2 and p.get('max_total') is None and p.get('max_eta_minutes') is None
        assert south['meta']['cart_replacement'] and south['cart']['cart_revision']==old['cart_revision']
        sweet=chat(h,'kuch meetha under 150');p=plan(sweet)
        assert p['max_total']==150 and p.get('max_eta_minutes') is None and sweet['meta']['cart_replacement']
        assert sweet['cart']['cart_revision']==old['cart_revision'] and not orders(h)
        accepted=chat(h,sweet['meta']['cart_replacement']['replace'])
        assert accepted['meta']['requires_confirmation'] and accepted['cart']['total']<=150
        assert accepted['cart']['eta_minutes']>30 and accepted['cart']['cart_revision']!=old['cart_revision']
        safe(accepted['cart']['items']); assert all(i['jain_friendly'] for i in accepted['cart']['items'])
        assert not orders(h)
        edit=chat(h,'make it two'); assert edit['cart']['total']<=150 and not orders(h)
        chat(h,'preview cart'); assert chat(h,'yes')['meta']['order_placed'] and len(orders(h))==1
        print('PASS screenshot sequence: new meal budget/ETA reset, Jain and peanut safety, replacement and separate consent')
        h=account(); initial=chat(h,'order something spicy under 300 that arrives in 30 minutes, no peanuts')
        old=initial['cart']; offer=chat(h,'kuch meetha under 150')
        assert offer['meta']['cart_replacement']; kept=chat(h,offer['meta']['cart_replacement']['keep'])
        assert kept['cart']['cart_revision']==old['cart_revision']
        out=chat(h,'something else under the same budget and delivery time');p=plan(out)
        assert p['max_total']==300 and p['max_eta_minutes']==30 and not orders(h)
        print('PASS keeping old cart retains its own original limits')
        h=account(); bad=chat(h,'order something spicy under 1 within 30 minutes')
        assert not bad['cart']['items']
        retry=chat(h,'something spicy');p=plan(retry)
        assert p['max_total']==1 and p['max_eta_minutes']==30 and not retry['cart']['items']
        out=chat(h,'North Indian food');p=plan(out)
        assert p.get('max_total') is None and p.get('max_eta_minutes') is None
        assert out['cart']['items'] and out['cart']['total']<=500
        safe(out['cart']['items'])
        print('PASS same-target retry retains limits; different named cuisine resets them')
        h=account(budget=300);out=chat(h,'South Indian food for two')
        result=next(t['result'] for t in out['tool_calls'] if t['tool']=='plan_meal')
        if any(x['within_profile_budget'] for x in result['options']):
            assert out['cart']['total']<=300
        else:
            assert out['cart']['total']>300 and 'Above your default profile budget' in out['reply']
        assert not orders(h)
        print('PASS default budget preference or transparent over-budget preview')
        h=account(diet='nonveg',allergens=[])
        out=chat(h,'order something spicy under 300 within 30 minutes, no peanuts, I am vegetarian')
        other=chat(h,'North Indian food');p=plan(other)
        assert p['veg_only'] and 'peanut' in p['exclude_allergens']
        assert p.get('max_total') is None and p.get('max_eta_minutes') is None
        print('PASS chat-only diet and allergen exclusions survive new named meals')
        print('ALL 5 MEAL CONTEXT CHECKS PASSED')
