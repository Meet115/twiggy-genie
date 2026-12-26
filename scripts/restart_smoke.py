"""Verify real HTTP and durable auth/cart/order data across two server processes.
Uses a temporary SQLite file and stable generated secret; no Docker/cloud required.
"""
import os, sys, tempfile, subprocess, socket, time, secrets
from pathlib import Path
import httpx
ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp, httpx.Client(timeout=5, trust_env=False) as c:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env={**os.environ,'TWIGGY_DB_PATH':str(Path(tmp)/'db.sqlite'),'TWIGGY_SECRET_KEY':secrets.token_urlsafe(48),'TWIGGY_FORCE_DETERMINISTIC':'1','TWIGGY_SIM_STAGE_SECONDS':'60'}
    proc=None
    def start():
        global proc
        proc=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            if proc.poll() is not None: raise RuntimeError('Server exited during startup')
            try:
                r=c.get(base+'/health'); r.raise_for_status(); assert r.json()['restaurants']==120 and r.json()['dishes']==3000
                return
            except httpx.HTTPError: time.sleep(.1)
        raise RuntimeError('Server readiness timed out')
    def stop():
        global proc
        if proc is not None:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill();proc.wait()
            proc=None
    def fresh():
        r=c.post(base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Bengaluru','budget':500});r.raise_for_status()
        return {'Authorization':'Bearer '+r.json()['token']}
    def rpc(h,name,args=None):
        response=c.post(base+'/mcp',headers={**h,'Accept':'application/json, text/event-stream'},json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}});response.raise_for_status()
        return response.json()['result']['structuredContent']
    try:
        start(); h=fresh(); other=fresh()
        assert rpc(h,'add_to_cart',{'dish_id':'D0001','quantity':10})['ok']
        preview=rpc(h,'preview_order'); assert preview['total']>2000 and preview['requires_high_value_confirm']
        cid=preview['confirmation_id']; assert not rpc(other,'place_order',{'confirmation_id':cid})['ok']
        assert rpc(h,'place_order',{'confirmation_id':cid,'confirm_high_value':True})['code']=='HIGH_VALUE_CONFIRM_REQUIRED'
        assert not c.get(base+'/api/orders',headers=h).json()['orders']
        stop(); start()
        assert rpc(h,'view_cart')['total']==preview['total'] and not rpc(other,'view_cart')['items']
        result=rpc(h,'place_order',{'confirmation_id':cid,'confirm_high_value':True});assert result['ok']
        oid=result['order']['order_id']; assert not rpc(h,'place_order',{'confirmation_id':cid,'confirm_high_value':True})['ok']
        assert not rpc(other,'track_order',{'order_id':oid})['ok']
        print('PASS persistent token, isolated cart, durable high-value challenge and single-use confirmation across restart')
        stop();start()
        assert rpc(h,'track_order',{'order_id':oid})['ok']
        assert rpc(h,'get_safety_passport',{'order_id':oid})['signature_valid']
        assert not rpc(other,'cancel_order',{'order_id':oid})['ok']
        assert rpc(h,'cancel_order',{'order_id':oid})['order']['status']=='CANCELLED'
        print('PASS persisted order, signed safety passport and owner-only cancellation across restart')
    finally: stop()
