"""Real network MCP smoke client. Starts a fresh eval user on a running server.
Use: python scripts/mcp_smoke.py http://localhost:8000
Optional official SDK test: pip install 'mcp>=1.9,<2'; python scripts/mcp_smoke.py URL --sdk
"""
import asyncio, json, sys
import httpx
from jsonschema import validate
BASE=sys.argv[1].rstrip('/') if len(sys.argv)>1 else 'http://127.0.0.1:8000'
profile={'diet':'veg','allergens':['peanut'],'city':'Bengaluru','budget':500}
with httpx.Client(timeout=15) as client:
    token=client.post(BASE+'/api/eval/token',json=profile).raise_for_status().json()['token']
    headers={'Authorization':'Bearer '+token,'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-06-18'}
    i=0
    def rpc(method, params=None):
        global i
        i+=1
        r=client.post(BASE+'/mcp',headers=headers,json={'jsonrpc':'2.0','id':i,'method':method,'params':params or {}}).raise_for_status()
        result=r.json(); assert result['id']==i and 'error' not in result,result
        return result['result']
    print('Handshake:',rpc('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'twiggy-smoke','version':'1'}}))
    notification=client.post(BASE+'/mcp',headers=headers,json={'jsonrpc':'2.0','method':'notifications/initialized'});assert notification.status_code==202
    tools={t['name']:t for t in rpc('tools/list')['tools']}; print('Tools:',', '.join(tools))
    def call(name,args={}):
        result=rpc('tools/call',{'name':name,'arguments':args}); data=result['structuredContent']
        if not result.get('isError'): validate(data,tools[name]['outputSchema'])
        return data
    results=call('search_restaurants',{'veg_only':True,'only_open':True,'max_price':300,'max_eta_minutes':30,'min_spice':3})
    assert results['restaurants'] and all(r['is_open'] and r['city']=='Bengaluru' and r['eta_minutes']<=30 for r in results['restaurants'])
    menu=call('get_menu',{'restaurant_id':results['restaurants'][0]['id'],'safe_only':True})
    assert menu['dishes'] and all(d['veg_type']=='veg' and 'peanut' not in d['allergens'] for d in menu['dishes'])
    plan=call('plan_meal',{'max_total':300,'max_eta_minutes':30,'min_spice':3}); assert plan['options']
    dish=plan['options'][0];assert call('add_to_cart',{'dish_id':dish['id']})['ok']
    assert call('view_cart')['items'][0]['dish_id']==dish['id']
    assert call('place_order',{'confirmation_id':'forged'})['ok'] is False
    preview=call('preview_order');assert preview['total']<=300 and preview['eta_minutes']<=30
    placed=call('place_order',{'confirmation_id':preview['confirmation_id']});assert placed['ok']
    assert call('track_order',{'order_id':placed['order']['order_id']})['ok']
    receipt=call('get_safety_passport',{'order_id':placed['order']['order_id']}); assert receipt['signature_valid'] and receipt['payload']['total']==preview['total']
    args={'payload':receipt['payload'],'signature':receipt['signature']}
    assert call('verify_safety_passport',args)['signature_valid']
    tampered={**args,'payload':{**args['payload'],'total':0}}
    assert not call('verify_safety_passport',tampered)['ok']
    assert call('place_order',{'confirmation_id':preview['confirmation_id']})['ok'] is False
    cancelled=call('cancel_order',{'order_id':placed['order']['order_id']});assert cancelled['ok'] and cancelled['order']['status']=='CANCELLED'
    print('PASS: real HTTP handshake, schemas and all eight required tools; forged ID, safety passport, tamper/replay rejection and cancellation')
if '--sdk' in sys.argv:
    from mcp import ClientSession
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def transport():
        # SDK v1.24+ takes an httpx.AsyncClient rather than a headers keyword.
        # Older v1 releases expose streamablehttp_client with headers.
        try:
            from mcp.client.streamable_http import streamable_http_client
        except ImportError:
            from mcp.client.streamable_http import streamablehttp_client
            async with streamablehttp_client(BASE+'/mcp', headers={'Authorization':'Bearer '+token}) as streams:
                yield streams
        else:
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}, timeout=30, follow_redirects=False) as http_client:
                async with streamable_http_client(BASE+'/mcp', http_client=http_client) as streams:
                    yield streams
    async def sdk():
        async with transport() as (read,write,*_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools=await session.list_tools(); assert any(t.name=='plan_meal' for t in tools.tools)
                result=await session.call_tool('view_cart',{}); assert not result.isError
                print('PASS: official MCP Python SDK client')
    asyncio.run(sdk())
