"""Mocked provider interoperability, not a live model benchmark."""
import os, sys, json, tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
with tempfile.TemporaryDirectory() as tmp:
    os.environ['TWIGGY_DB_PATH']=str(Path(tmp)/'explore.db')
    os.environ.pop('TWIGGY_FORCE_DETERMINISTIC',None)
    from fastapi.testclient import TestClient
    from app.main import app
    from app import agent
    with TestClient(app) as client:
        def token():
            return {'Authorization':'Bearer '+client.post('/api/eval/token',json={'diet':'veg','city':'Bengaluru','allergens':['peanut'],'budget':500}).json()['token']}
        def fake_response(name,args):
            response=MagicMock();response.json.return_value={'choices':[{'message':{'tool_calls':[{'function':{'name':name,'arguments':json.dumps(args)}}]}}],'usage':{'prompt_tokens':100,'completion_tokens':20}}
            return response
        def exercise(name,args):
            h=token();provider=MagicMock();provider.__enter__.return_value=provider;provider.post.return_value=fake_response(name,args)
            with patch.object(agent,'LLM_API_KEY','test-placeholder'),patch.object(agent.httpx,'Client',return_value=provider):
                out=client.post('/api/chat',headers=h,json={'message':'explore a satisfying meal under 300 without peanuts'}).json()
            sent=provider.post.call_args.kwargs['json'];assert [x['function']['name'] for x in sent['tools']]==['plan_meal']
            assert not out['cart']['items'] and not out['meta']['order_placed'] and not client.get('/api/orders',headers=h).json()['orders']
            assert all(x['tool'] in {'view_cart','plan_meal','get_menu'} for x in out['tool_calls'])
            assert all(x['total']<=300 and x['veg_type']=='veg' and 'peanut' not in x['allergens'] for x in out['meta'].get('decision_board',[]))
            return out
        out=exercise('plan_meal',{'cuisine':'South Indian'});assert out['meta']['engine']=='llm_assisted_read_only_mcp' and out['meta']['decision_board'] and out['estimated_cost_usd']>0
        print('PASS mocked provider read-only plan_meal call with actual safe catalogue results, usage and no writes')
        for name,args in [('place_order',{'confirmation_id':'forged'}),('plan_meal',{'max_total':100000,'exclude_allergens':[]})]:
            out=exercise(name,args);assert out['meta']['llm_exploration_unavailable'] and out['meta']['engine']=='deterministic_local_mcp'
        print('PASS malicious/invalid model tool or override rejected; deterministic read-only fallback')
        print('ALL 2 MOCKED LLM CHECKS PASSED')
