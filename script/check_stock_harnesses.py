"""Run real stock CLIs against a local protocol fixture; no paid calls or credentials.

Requires Docker. Example: python script/check_stock_harnesses.py --tools ../openrsi-problems
"""
import argparse,json,os,shutil,sys,tempfile,uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
MANAGER=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--tools',type=Path,required=True)
parser.add_argument('--dungeness',type=Path)
parser.add_argument('--reject-after-candidate',action='store_true')
args=parser.parse_args()
TOOLS=args.tools.resolve()
sys.path[:0]=[str(MANAGER/'tools/local-dashboard'),str(MANAGER/'src'),str(TOOLS/'script')]
import problem as author,draft_run,draft_local_run as local
if args.dungeness:os.environ['OPENRSI_LOCAL_DUNGENESS']=str(args.dungeness.resolve())
from harness_registry import HarnessRegistry
import starter_harnesses
base='python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7'
fixture='openrsi-stock-fixture-'+uuid.uuid4().hex
with tempfile.TemporaryDirectory(prefix='stock-protocol-') as temporary:
 root=Path(temporary);source=root/'source';shutil.copytree(TOOLS/'examples/addition-chain',source)
 (root/'state').mkdir();starter_harnesses.prepare(root,HarnessRegistry(root/'state'))
 try:
  author.docker('run','-d','--name',fixture,'--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--mount',f'type=bind,src={MANAGER / "tests/fixtures/stock-provider.py"},dst=/provider.py,readonly','--env','REJECT_AFTER_CANDIDATE='+('1' if args.reject_after_candidate else ''),base,'python','/provider.py')
  address=next(iter(json.loads(author.docker('inspect',fixture))[0]['NetworkSettings']['Networks'].values()))['IPAddress']
  for stock,provider,model in [('stock-codex','openai','gpt-6.2-sol'),('stock-claude-code','claude-subscription','claude-opus-5-5')]:
   harness=root/'harness'/stock/'v1'
   credentials=root/'credentials.json';credentials.write_text(json.dumps({local.KEYS[provider]:'fixture-secret', 'CLAUDE_ACCESS_TOKEN_EXPIRES_AT':'2099-01-01T00:00:00Z'}));credentials.chmod(0o600)
   config={'model':{'provider':provider,'name':model,'reasoning_effort':'high'},'max_elapsed_ms':90000,'max_cost_microusd':1000000,'credentials_file':str(credentials)}
   output=Path(tempfile.mkdtemp(prefix='openrsi-'+stock+'-'))/'evidence'
   original=local.gateway_environment
   def fixture_environment(*args):return {**original(*args),'OPENAI_UPSTREAM_BASE_URL':f'http://{address}:8080/v1','ANTHROPIC_UPSTREAM_BASE_URL':f'http://{address}:8080/v1','CLAUDE_SUBSCRIPTION_UPSTREAM_BASE_URL':f'http://{address}:8080/v1'}
   runner=local.LocalHarness(author,config,output)
   adapter=SimpleNamespace(**{**vars(author),'reference_candidate':runner})
   with patch.object(local,'gateway_environment',fixture_environment):report=draft_run.run(adapter,source,None,output,harness,harness_builder=local.build_harness)
   report.update(runner.metadata);author.write_json(output/'report.json',report)
   print(json.dumps({'stock':stock,'output':str(output),'score':report.get('result'),'exit_code':report.get('harness_exit_code'),'usage':report.get('usage')}),flush=True)
   print(author.docker('logs',fixture),flush=True)
   assert report.get('passed'),report
   assert report['result']['score']==5,report
   assert report['harness_exit_code']==(2 if args.reject_after_candidate else 0),report
   assert report['usage']['model_requests']>=1,report
   if args.reject_after_candidate:
    assert report['usage']['model_requests']==2,report
    assert (output/'harness-recovery/recovery-stop.json').is_file()
   else:assert report['usage']['model_accounting_state']=='settled',report
 finally:author.docker('rm','-f',fixture)
