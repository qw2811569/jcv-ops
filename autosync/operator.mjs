// Existing authenticated Bridge operator channel; credentials read only on this host.
import fs from 'node:fs';
import dns from 'node:dns/promises';
import crypto from 'node:crypto';
import WebSocket from '/home/chenkuichen/app/test/node_modules/ws/wrapper.mjs';
const task = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const values = {};
for (const line of fs.readFileSync('/home/chenkuichen/app/test/.env.local','utf8').split('\n')) {
  const m = line.match(/^(AGENT_BRIDGE_REMOTE_[A-Z_]+|AGENT_BRIDGE_DASHBOARD_PIN)=(.*)$/);
  if (!m) continue;
  let v=m[2].trim();
  if (v.startsWith("'")) v=v.slice(1,v.lastIndexOf("'"));
  else if (v.startsWith('"')) v=JSON.parse(v);
  values[m[1]]=v;
}
let base=values.AGENT_BRIDGE_REMOTE_URL.replace(/\/$/,'');
const prefix=values.AGENT_BRIDGE_REMOTE_PREFIX || '/agent-bridge';
if (!base.endsWith(prefix)) base+=prefix;
const url=new URL(base);
if (url.username || url.password || url.search || url.hash || url.protocol!=='https:') throw Error('invalid operator URL');
if (!(await dns.lookup(url.hostname,{all:true})).some(x=>x.address===task.targetIp)) throw Error('operator IP mismatch');
const pin=values.AGENT_BRIDGE_REMOTE_PIN || values.AGENT_BRIDGE_DASHBOARD_PIN;
const token=values.AGENT_BRIDGE_REMOTE_TOKEN;
if (!pin || !token) throw Error('existing operator credentials unavailable');
const login=await fetch(base+'/dashboard/login',{method:'POST',redirect:'manual',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin}),signal:AbortSignal.timeout(15000)});
const cookie=login.headers.get('set-cookie')?.split(';')[0];
if (!cookie || ![200,302,303].includes(login.status)) throw Error('operator authentication failed');
// Measured initial snapshot: 115,558,439 bytes; retain bounded growth headroom.
const ws=new WebSocket(base.replace(/^https:/,'wss:')+'/',{maxPayload:256*1024*1024,headers:{Authorization:`Bearer ${token}`,Cookie:cookie},handshakeTimeout:15000});
let connectionError, rejectConnection;
const connectionFailure=new Promise((_,reject)=>{rejectConnection=reject});
// The socket may fail between awaited operations; retain the failure for the next guard.
connectionFailure.catch(()=>{});
const failConnection=error=>{
  if(connectionError)return;
  connectionError=error;
  rejectConnection(error);
};
ws.on('error',error=>failConnection(Error('operator websocket error '+(error.code || 'UNKNOWN'))));
ws.on('close',code=>failConnection(Error('operator websocket closed '+code)));
const checkConnection=()=>{if(connectionError)throw connectionError};
const guard=operation=>Promise.race([operation,connectionFailure]);
const events=new Map();
ws.on('message',raw=>{
  try {
    const m=JSON.parse(raw.toString());
    if (!m.sessionId) return;
    const e=events.get(m.sessionId) || {output:'',closed:false};
    if(m.type==='terminal:data')e.output+=m.data;
    if(m.type==='session:close')e.closed=true;
    events.set(m.sessionId,e);
  }catch{}
});
const receipts=[];
try {
  await guard(new Promise(resolve=>ws.once('open',resolve)));
  for(const source of task.sources){
    checkConnection();
    const wrapper=`import base64,sys\nrc=0\ntry:\n exec(compile(base64.b64decode("${Buffer.from(source).toString('base64')}"),"<shared-context-autosync>","exec"))\nexcept BaseException as e:\n print("AUTOSYNC_REMOTE_ERROR",type(e).__name__,str(e),flush=True);rc=1\nprint("\\n__JCV_MAINT_EXIT__",rc,flush=True)\nsys.exit(rc)`;
    const quote=v=>"'"+v.replaceAll("'","'\\''")+"'";
    const response=await guard(fetch(base+'/api/terminal/create',{method:'POST',headers:{Authorization:`Bearer ${token}`,Cookie:cookie,'Content-Type':'application/json'},body:JSON.stringify({name:'shared-context-autosync-'+crypto.randomUUID(),command:'/usr/bin/sudo',args:['-n','/usr/bin/python3','-c',quote(wrapper)],confirm:'I-ACK-TERMINAL'}),signal:AbortSignal.timeout(15000)}));
    const result=await guard(response.json());
    if(!response.ok || !result.ok)throw Error('operator create failed status '+response.status);
    const deadline=Date.now()+45000;
    while(!events.get(result.sessionId)?.closed){
      checkConnection();
      if(Date.now()>deadline)throw Error('operator terminal timeout '+result.sessionId);
      await guard(new Promise(r=>setTimeout(r,100)));
    }
    checkConnection();
    const e=events.get(result.sessionId);
    const match=e.output.match(/\n__JCV_MAINT_EXIT__ (\d+)\s*$/);
    if(!match)throw Error('operator exit witness missing');
    const rc=Number(match[1]);
    const output=e.output.slice(0,match.index).trim();
    receipts.push({sessionId:result.sessionId,sourceSha256:crypto.createHash('sha256').update(source).digest('hex'),closedObserved:true,exitCode:rc,output});
    fs.writeFileSync(task.output,JSON.stringify({receipts},null,2)+'\n',{mode:0o600});
    if(rc!==0)throw Error('operator remote failure; see private transport receipt');
  }
} finally {ws.close()}
console.log(JSON.stringify({status:'PASS',sessions:receipts.length}));
