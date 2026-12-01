import importlib.util,json,os,shutil,sys,tempfile,uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import argparse
parser=argparse.ArgumentParser(description='No-cost Docker integration test: local harness → Dungeness gateway → fixture provider → trusted evaluator.')
parser.add_argument('--problem-tools',type=Path,required=True)
parser.add_argument('--dungeness',type=Path,required=True)
args=parser.parse_args()
MANAGER=Path(__file__).resolve().parents[2]
TOOLS=args.problem_tools.resolve()
sys.path[:0]=[str(MANAGER/'tools/local-dashboard'),str(MANAGER/'src'),str(TOOLS/'script')]
import problem as author, draft_run, draft_local_run as local
os.environ['OPENRSI_LOCAL_DUNGENESS']=str(args.dungeness.resolve())
base='python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7'
fixture='openrsi-provider-fixture-'+uuid.uuid4().hex
with tempfile.TemporaryDirectory(prefix='openrsi-model-protocol-') as temporary:
 root=Path(temporary);source=root/'source';shutil.copytree(TOOLS/'examples/addition-chain',source)
 provider=root/'provider.py';provider.write_text('''import json
from http.server import BaseHTTPRequestHandler,HTTPServer
class H(BaseHTTPRequestHandler):
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  assert self.headers.get('Authorization')=='Bearer fixture-secret'
  result={'id':'fixture','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'[1,2,3,5,10,15]'},'finish_reason':'stop'}],'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}}
  data=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def log_message(self,*args):pass
HTTPServer(('0.0.0.0',8080),H).serve_forever()
''')
 harness=root/'harness';shutil.copytree(source/'reference',harness)
 (harness/'agent.py').write_text('''import json,os,socket,urllib.request
from pathlib import Path
assert not Path('/run/model-access.json').exists()
assert os.environ['OPENAI_API_KEY']=='testbed'
try:
 socket.create_connection(('1.1.1.1',443),timeout=1)
except OSError:pass
else:raise AssertionError('Harness has direct Internet access')
task=json.loads(Path(os.environ['OPENRSI_TASK']).read_text())
request=urllib.request.Request(task['gateway']+'/chat/completions',data=json.dumps({'model':task['model'],'messages':[{'role':'user','content':'Find a chain'}],'max_tokens':100}).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer testbed'})
try:
 with urllib.request.urlopen(request,timeout=30) as reply: result=json.load(reply)
except urllib.error.HTTPError as error:
 print(error.read().decode());raise
out=Path(os.environ['CANDIDATE_PATH']);out.mkdir();(out/'chain.json').write_text(result['choices'][0]['message']['content'])
''')
 credentials=root/'credentials.json';credentials.write_text(json.dumps({'OPENAI_API_KEY':'fixture-secret'}));credentials.chmod(0o600)
 config={'model':{'provider':'openai','name':'gpt-6.2-sol','reasoning_effort':'medium'},'max_elapsed_ms':60000,'max_cost_microusd':1000000,'credentials_file':str(credentials)}
 output=TOOLS/'local'/('model-gateway-e2e-'+uuid.uuid4().hex[:8])
 try:
  author.docker('run','-d','--name',fixture,'--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--mount',f'type=bind,src={provider},dst=/provider.py,readonly',base,'python','/provider.py')
  address=json.loads(author.docker('inspect',fixture))[0]['NetworkSettings'].get('IPAddress')
  if not address: address=next(iter(json.loads(author.docker('inspect',fixture))[0]['NetworkSettings']['Networks'].values()))['IPAddress']
  original=local.gateway_environment
  def fixture_environment(*args):return {**original(*args),'OPENAI_UPSTREAM_BASE_URL':f'http://{address}:8080/v1'}
  runner=local.LocalHarness(author,config,output)
  adapter=SimpleNamespace(**{**vars(author),'reference_candidate':runner})
  with patch.object(local,'gateway_environment',fixture_environment):report=draft_run.run(adapter,source,None,output,harness)
  report.update(runner.metadata);author.write_json(output/'report.json',report)
  assert report.get('passed'),report
  assert report['result']['score']==5,report
  assert report['usage']['model_requests']==1,report
  assert report['usage']['model_accounting_state']=='settled',report
  assert 'fixture-secret' not in json.dumps(report)
  print(json.dumps({'output':str(output),'score':report['result']['score'],'usage':report['usage'],'isolation':'no credentials in harness; no direct Internet','provider':'local fixture; no paid calls'}))
 finally:author.docker('rm','-f',fixture)
