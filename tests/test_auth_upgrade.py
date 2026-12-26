"""Check real account creation, separate sessions and sign-out across REST/MCP."""
import os, sys, tempfile
from pathlib import Path
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH']=str(Path(tmp)/'auth.db')
    from app.main import app
    from app.db import init_db
    init_db()
    c=TestClient(app)
    signup={'name':'Riya Test','email':'riya@example.com','password':'Example-Only-123!','diet':'jain','allergens':['peanut'],'city':'Pune','address':'Test address','budget':450}
    r=c.post('/api/auth/signup',json=signup);assert r.status_code==200,r.text
    d=r.json();token=d['token'];user=d['user'];h={'Authorization':'Bearer '+token}
    assert all(user[k]==signup[k] for k in ['name','email','diet','allergens','city','address','budget'])
    assert c.post('/api/auth/login',json={'email':signup['email'],'password':'wrong'}).status_code==401
    assert c.post('/api/auth/signup',json=signup).status_code==400
    print('PASS signup preferences, wrong password, duplicate account')
    r=c.post('/api/auth/login',json={'email':signup['email'],'password':signup['password']});assert r.status_code==200
    h2={'Authorization':'Bearer '+r.json()['token']}; assert h!=h2
    rpc={'jsonrpc':'2.0','id':1,'method':'tools/list'}
    assert c.get('/api/auth/me',headers=h).status_code==200 and c.post('/mcp',json=rpc,headers=h).status_code==200
    assert c.post('/api/auth/logout',headers=h).status_code==200
    assert c.get('/api/auth/me',headers=h).status_code==401 and c.post('/mcp',json=rpc,headers=h).status_code==401
    assert c.get('/api/auth/me',headers=h2).status_code==200 and c.post('/mcp',json=rpc,headers=h2).status_code==200
    assert c.post('/api/auth/logout').status_code==401
    print('PASS signed-out bearer rejected by REST and MCP; separate session remains valid')
    init_db(seed=False)
    assert c.get('/api/auth/me',headers=h).status_code==401
    ev=c.post('/api/eval/token',json={'diet':'veg','allergens':['peanut'],'city':'Bengaluru','budget':500});assert ev.status_code==200
    eh={'Authorization':'Bearer '+ev.json()['token']};assert c.post('/mcp',headers=eh,json=rpc).status_code==200
    print('PASS persistent revocation and unchanged evaluator token contract')
