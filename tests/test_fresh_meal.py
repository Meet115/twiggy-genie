"""Regression for demo meal switching and light Jain lunch."""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH'] = str(Path(tmp) / 'fresh.db')
    os.environ['TWIGGY_FORCE_DETERMINISTIC'] = '1'
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        token = c.post('/api/eval/token', json={'diet':'veg','city':'Bengaluru','allergens':['peanut'],'budget':500}).json()['token']
        h = {'Authorization': 'Bearer '+token}
        def chat(text):
            r=c.post('/api/chat',headers=h,json={'message':text}); r.raise_for_status(); return r.json()
        bad=chat('order something spicy under 1 within 30 minutes, no peanuts')
        assert not bad['cart']['items'] and 'Active limits' in bad['reply']
        chat('start fresh')
        jain=chat('get me a light jain lunch')
        assert jain['cart']['items'] and jain['meta']['requires_confirmation'], jain['reply']
        assert all(i['jain_friendly'] and i['veg_type']=='veg' and 'peanut' not in i['allergens'] for i in jain['cart']['items'])
        cid=next(t['result']['confirmation_id'] for t in jain['tool_calls'] if t['tool']=='preview_order')
        chat('start fresh')
        rpc=c.post('/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'place_order','arguments':{'confirmation_id':cid}}}).json()
        assert not rpc['result']['structuredContent']['ok']
        sweets=chat('kuch meetha under 150')
        assert sweets['meta']['requires_confirmation'] and sweets['cart']['total']<=150
        assert all(i['veg_type']=='veg' and 'peanut' not in i['allergens'] for i in sweets['cart']['items'])
        assert not chat('make it two')['cart']['total']>150
        assert not c.get('/api/orders',headers=h).json()['orders']
        print('PASS fresh order clears old constraints, light Jain lunch finds food, old confirmation rejected, profile safety and multi-turn budget retained')
