"""Local protocol fixture: never contacts a model provider."""
import json, os
from http.server import BaseHTTPRequestHandler, HTTPServer
count={}
class H(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  model=body['model'];n=count.get(model,0);count[model]=n+1
  assert self.headers.get('Authorization')=='Bearer fixture-secret' or self.headers.get('x-api-key')=='fixture-secret'
  print(json.dumps({'request':n,'path':self.path,'keys':list(body),'tools':[t.get('name') or t.get('function',{}).get('name') for t in body.get('tools',[])]}),flush=True)
  if n and os.environ.get('REJECT_AFTER_CANDIDATE'):
   data=b'{"type":"error","error":{"type":"authentication_error","message":"Fixture stopped after candidate"}}'
   self.send_response(401);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
  if self.path.endswith('count_tokens'):
   data=b'{"input_tokens":100}';typ='application/json'
  elif '/responses' in self.path:
   tools=body.get('tools',[])
   names=[t.get('name') for t in tools]
   if n==0:
    name=next((t for t in ('exec_command','shell_command','shell') if t in names),None)
    assert name,names
    cmd="mkdir -p answer && printf '[1,2,3,5,10,15]\\n' > answer/chain.json"
    args={'command':cmd} if name=='shell_command' else {'cmd':cmd} if name=='exec_command' else {'command':['bash','-lc',cmd]}
    item={'type':'function_call','id':'fc_fixture','call_id':'call_fixture','name':name,'arguments':json.dumps(args),'status':'completed'}
   else:item={'type':'message','id':'msg_fixture','role':'assistant','status':'completed','content':[{'type':'output_text','text':'Saved candidate.','annotations':[]}]}
   response={'id':'resp_fixture_'+str(n),'object':'response','created_at':1,'model':model,'status':'completed','output':[item],'usage':{'input_tokens':100,'output_tokens':20,'total_tokens':120,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
   events=[{'type':'response.created','response':{**response,'status':'in_progress','output':[]}}, {'type':'response.output_item.added','output_index':0,'item':{**item,'arguments':''} if n==0 else item}, {'type':'response.output_item.done','output_index':0,'item':item},{'type':'response.completed','response':response}]
   if n==0:events.insert(2,{'type':'response.function_call_arguments.delta','item_id':'fc_fixture','output_index':0,'delta':item['arguments']})
   data=''.join('data: '+json.dumps(e)+'\n\n' for e in events).encode();typ='text/event-stream'
  else:
   item={'type':'tool_use','id':'tool_fixture','name':'Bash','input':{'command':"mkdir -p answer && printf '[1,2,3,5,10,15]\\n' > answer/chain.json"}} if n==0 else {'type':'text','text':'Saved candidate.'}
   message={'id':'msg_fixture_'+str(n),'type':'message','role':'assistant','model':model,'content':[],'stop_reason':None,'stop_sequence':None,'usage':{'input_tokens':100,'output_tokens':0}}
   events=[{'type':'message_start','message':message},{'type':'content_block_start','index':0,'content_block':{**item,'input':{}} if n==0 else {'type':'text','text':''}},{'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':json.dumps(item['input'])} if n==0 else {'type':'text_delta','text':item['text']}},{'type':'content_block_stop','index':0},{'type':'message_delta','delta':{'stop_reason':'tool_use' if n==0 else 'end_turn','stop_sequence':None},'usage':{'output_tokens':20}},{'type':'message_stop'}]
   data=''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events).encode();typ='text/event-stream'
  self.send_response(200);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
HTTPServer(('0.0.0.0',8080),H).serve_forever()
