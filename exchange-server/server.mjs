import http from 'node:http';
import { randomUUID } from 'node:crypto';
import { pathToFileURL } from 'node:url';

export const marketCodes = rows => [...new Set(rows.filter(r => typeof r.market === 'string' && r.market.startsWith('KRW-')).map(r=>r.market))].sort();
export function quoteOf(a, receivedAt) {
  if (!a || typeof a.code !== 'string' || !Number.isFinite(a.trade_price) || a.trade_price <= 0 || !Number.isFinite(a.trade_timestamp) || !Number.isFinite(a.timestamp)) return null;
  return {market:a.code, price:a.trade_price, changeRate:Number.isFinite(a.signed_change_rate)?a.signed_change_rate*100:null, tradeAt:a.trade_timestamp, sourceAt:a.timestamp, receivedAt, sourceLagMs:receivedAt-a.timestamp, streamType:a.stream_type};
}
export function start() {
 const markets=new Map(), quotes=new Map(), pending=new Map(), clients=new Set();
 let socket=null, subscribed='', lastFrame=0, connectedAt=0, retryAt=0, failures=0, lastList=0, listError=null, socketError=null, refreshing=false, seq=0;
 const now=()=>Date.now();
 const online=()=>socket?.readyState===WebSocket.OPEN && lastFrame>0 && now()-lastFrame<45000;
 const health=()=>({connected:online(), marketCount:markets.size, quoteCount:quotes.size, lastFrame,lastList, marketListAgeMs:lastList?now()-lastList:null, marketListError:listError, socketError, serverTime:now(), sequence:seq, ready:!!(online()&&lastList&&now()-lastList<15*60000&&markets.size&&quotes.size===markets.size)});
 const snapshot=()=>({health:health(), markets:[...markets.values()], quotes:[...quotes.values()]});
 function backoff(){retryAt=now()+Math.min(60000,2000*2**Math.min(failures++,5));}
 function connect(){
  const codes=[...markets.keys()].sort(), key=codes.join(',');
  if(!codes.length||now()<retryAt)return;
  if(socket&&key===subscribed&&((socket.readyState===WebSocket.CONNECTING&&now()-connectedAt<15000)||(socket.readyState===WebSocket.OPEN&&now()-Math.max(connectedAt,lastFrame)<45000)))return;
  const old=socket;socket=null;if(old){try{old.close()}catch{}}
  quotes.clear();pending.clear();lastFrame=0;seq++;
  try{
   const s=new WebSocket('wss://api.upbit.com/websocket/v1');socket=s;subscribed=key;connectedAt=now();s.binaryType='arraybuffer';
   s.addEventListener('open',()=>{if(socket!==s)return;try{s.send(JSON.stringify([{ticket:randomUUID()},{type:'ticker',codes},{format:'DEFAULT'}]))}catch{socketError='Subscription send failed';s.close()}});
   s.addEventListener('message',async e=>{try{
    const raw=typeof e.data==='string'?e.data:e.data instanceof ArrayBuffer?new TextDecoder().decode(e.data):await e.data.text();
    if(socket!==s||raw==='PONG')return;const a=JSON.parse(raw);
    if(a.error){socketError=String(a.error.name||'Subscription error');s.close();return}
    const q=quoteOf(a,now());if(!q||!markets.has(q.market))return;
    const prior=quotes.get(q.market);lastFrame=now();failures=0;socketError=null;
    if(prior&&prior.tradeAt>q.tradeAt)return;quotes.set(q.market,q);pending.set(q.market,q);
   }catch{socketError='Invalid upstream frame'}});
   s.addEventListener('error',()=>{if(socket===s){socketError='Upstream socket error';try{s.close()}catch{} }});
   s.addEventListener('close',()=>{if(socket===s){socket=null;lastFrame=0;backoff()}});
  }catch{socketError='WebSocket connection failed';backoff()}
 }
 async function refreshMarkets(){
  if(refreshing)return;refreshing=true;
  try{
   const r=await fetch('https://api.upbit.com/v1/market/all?is_details=false',{signal:AbortSignal.timeout(12000)});
   if(!r.ok)throw Error('HTTP '+r.status);
   const a=await r.json();if(!Array.isArray(a))throw Error('Invalid market response');const codes=marketCodes(a);if(!codes.length)throw Error('Empty KRW market response');
   const byCode=new Map(a.map(x=>[x.market,x]));markets.clear();for(const m of codes){const v=byCode.get(m);markets.set(m,{market:m,name:v.korean_name,englishName:v.english_name})}
   for(const k of quotes.keys())if(!markets.has(k)){quotes.delete(k);pending.delete(k)}
   lastList=now();listError=null;connect();
  }catch(e){listError=String(e.message)}finally{refreshing=false}
 }
 function emit(res,type,payload){if(res.destroyed)return false;try{const ok=res.write('event: '+type+'\ndata: '+JSON.stringify(payload)+'\n\n');if(!ok){res.destroy();return false}return true}catch{return false}}
 function json(res,p,status=200){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});res.end(JSON.stringify(p))}
 const server=http.createServer((req,res)=>{
  const path=new URL(req.url,'http://localhost').pathname;
  if(req.method!=='GET')return json(res,{error:'Method not allowed'},405);
  if(path==='/health')return json(res,health());
  if(path==='/api/markets')return json(res,snapshot());
  if(path==='/api/stream'){
   if(clients.size>=10)return json(res,{error:'Too many streams'},503);
   res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache, no-transform','Connection':'keep-alive','X-Accel-Buffering':'no'});
   if(!emit(res,'snapshot',snapshot()))return;clients.add(res);res.on('close',()=>clients.delete(res));return;
  }
  if(path==='/')return json(res,{service:'Turtle Exchange market feed',mode:'read-only public quotes',endpoints:['/health','/api/markets','/api/stream']});
  return json(res,{error:'Not found'},404);
 });
 const timers=[setInterval(connect,1000),setInterval(refreshMarkets,5*60000),setInterval(()=>{
  if(!pending.size)return;const p={sequence:++seq,serverTime:now(),quotes:[...pending.values()]};pending.clear();for(const c of clients)if(!emit(c,'quotes',p))clients.delete(c);
 },100),setInterval(()=>{for(const c of clients)if(!emit(c,'snapshot',snapshot()))clients.delete(c)},10000),setInterval(()=>{if(socket?.readyState===WebSocket.OPEN){try{socket.send('PING')}catch{}}},30000)];
 server.listen(Number(process.env.PORT)||8080,'0.0.0.0',()=>{console.log('Turtle read-only feed listening');void refreshMarkets()});
 const stop=()=>{for(const t of timers)clearInterval(t);for(const c of clients)c.end();clients.clear();try{socket?.close()}catch{}server.close()};
 process.once('SIGTERM',stop);process.once('SIGINT',stop);return {server,stop};
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href)start();
