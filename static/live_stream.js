// Real-time data ingestion visualizer for the Tracker dashboard.
function createLiveStream(opts){
 const host=opts.container;
 if(!host)return {start(){},stop(){},refresh(){},setActive(){}};

 let active=false, paused=false, busy=false, timer=null, tickTimer=null;
 let pollMs=1000, sinceId=0, lastDevice='';
 let events=[], arrivalTimes=[], lastArrivalAt=0, lastGapMs=null;
 let mqttState={enabled:false,connected:false,last_received_at:null};
 let configs={}, batches=[];
 let hasPolled=false, serverReachable=true, lastPollError='', lastFlowDur='';
 const expandedIds=new Set();

 const el=(tag,cls,text)=>{
  const node=document.createElement(tag);
  if(cls)node.className=cls;
  if(text!==undefined)node.textContent=text;
  return node;
 };

 // Build static skeleton once
 const toolbar=el('div','live-toolbar');
 const pauseBtn=el('button','secondary','Pause feed');pauseBtn.type='button';
 const clearBtn=el('button','secondary','Clear view');clearBtn.type='button';
 const rateWrap=el('label','live-rate-label','Poll ');
 const rateSel=el('select','live-rate-select');
 for(const [v,lbl] of [['500','500 ms'],['1000','1 s'],['2000','2 s']]){
  const o=document.createElement('option');o.value=v;o.textContent=lbl;if(v==='1000')o.selected=true;rateSel.append(o);
 }
 rateWrap.append(rateSel);
 const liveBadge=el('span','live-pill','Waiting…');
 toolbar.append(liveBadge,rateWrap,pauseBtn,clearBtn);

 // Animated pipeline bar
 const pipe=el('div','live-pipeline');
 const nodes=[
  {id:'device',title:'ESP32 Tracker',sub:'GPS + IMU'},
  {id:'transport',title:'MQTT / HTTPS',sub:'Cellular TLS'},
  {id:'server',title:'Railway Server',sub:'SQLite ingest'},
  {id:'ui',title:'Dashboard',sub:'Live render'}
 ];
 const nodeEls={}, linkEls=[];
 nodes.forEach((n,i)=>{
  const box=el('div','pipe-node');
  const dot=el('span','pipe-dot');
  const t=el('strong','',n.title);
  const s=el('small','',n.sub);
  box.append(dot,t,s);
  nodeEls[n.id]={box,dot,sub:s};
  pipe.append(box);
  if(i<nodes.length-1){
   const link=el('div','pipe-link');
   const track=el('span','pipe-track');
   const orbs=[el('span','pipe-orb orb-1'),el('span','pipe-orb orb-2'),el('span','pipe-orb orb-3')];
   const pulse=el('span','pipe-pulse');
   track.append(...orbs,pulse);
   const marker=el('span','pipe-marker','…');
   marker.setAttribute('role','status');
   marker.setAttribute('aria-label','Checking connection');
   const rateTag=el('span','pipe-rate-tag','—');
   link.append(track,marker,rateTag);
   linkEls.push({link,orbs,pulse,marker,rateTag});
   pipe.append(link);
  }
 });
 const pipeSpeed=el('div','pipe-speed');
 const speedTarget=el('span','pipe-speed-target','Target: —');
 const speedMeter=el('div','pipe-speed-meter');
 const speedFill=el('div','pipe-speed-fill');
 speedMeter.append(speedFill);
 const speedActual=el('span','pipe-speed-actual','Live: 0 pkt/s · 0 B/s');
 pipeSpeed.append(speedTarget,speedMeter,speedActual);
 const pipeDiag=el('div','pipe-diag','Checking pipeline links…');

 // KPI metric cards
 const kpis=el('div','live-kpis');
 const makeKpi=(label,init)=>{
  const card=el('div','live-kpi');
  const lbl=el('small','',label);
  const val=el('strong','',init);
  const sub=el('span','', '');
  card.append(lbl,val,sub);
  kpis.append(card);
  return {val,sub};
 };
 const kpiRate=makeKpi('Packets / min','0');
 const kpiGap=makeKpi('Last arrival gap','—');
 const kpiLatency=makeKpi('Sample → server delay','—');
 const kpiLast=makeKpi('Last packet age','—');

 // Scrolling real-time arrival chart
 const chartWrap=el('div','live-chart-wrap');
 const chartHead=el('div','live-section-head');
 chartHead.append(el('h3','','Real-time arrival timeline (last 60 s)'),el('small','','Green = good GPS · Amber = weak GPS · Grey = no fix'));
 const canvas=document.createElement('canvas');
 canvas.className='live-chart';
 canvas.setAttribute('role','img');
 canvas.setAttribute('aria-label','Real-time incoming packet timeline over the last 60 seconds');
 chartWrap.append(chartHead,canvas);

 // Recent batches strip
 const batchWrap=el('div','live-batches');
 const batchList=el('div','live-batch-list');
 batchWrap.append(el('h3','','Recent batches'),batchList);

 // Live stream log
 const feedWrap=el('div','live-feed-wrap');
 const feedHead=el('div','live-section-head');
 const feedCount=el('small','','0 packets shown');
 feedHead.append(el('h3','','Incoming data stream (click a row for raw JSON)'),feedCount);
 const feedList=el('div','live-feed-list');
 feedWrap.append(feedHead,feedList);

 host.replaceChildren(toolbar,pipe,pipeSpeed,pipeDiag,kpis,chartWrap,batchWrap,feedWrap);

 function pulsePipeline(){
  for(const k of Object.keys(nodeEls)){
   nodeEls[k].box.classList.remove('active');
   void nodeEls[k].box.offsetWidth;
   nodeEls[k].box.classList.add('active');
  }
  linkEls.forEach((l,idx)=>{
   if(l.link.classList.contains('broken'))return;
   l.pulse.classList.remove('go');
   void l.pulse.offsetWidth;
   setTimeout(()=>l.pulse.classList.add('go'), idx*90);
  });
 }

 function formatTime(iso){
  const d=new Date(iso);
  if(Number.isNaN(d.getTime()))return iso||'—';
  return d.toLocaleTimeString([],{hour12:false})+'.'+String(d.getMilliseconds()).padStart(3,'0');
 }

 function formatMs(ms){
  if(ms==null||!Number.isFinite(ms))return '—';
  return ms<1000?Math.round(ms)+' ms':(ms/1000).toFixed(2)+' s';
 }

 function formatRate(pktPerSec){
  if(!Number.isFinite(pktPerSec)||pktPerSec<=0)return '0 pkt/s';
  if(pktPerSec>=1)return pktPerSec.toFixed(pktPerSec>=10?1:2)+' pkt/s';
  return (pktPerSec*60).toFixed(1)+' pkt/min';
 }

 function formatBytesPerSec(bps){
  if(!Number.isFinite(bps)||bps<=0)return '0 B/s';
  if(bps>=1024)return (bps/1024).toFixed(2)+' KB/s';
  return Math.round(bps)+' B/s';
 }

 function flowDurationForMs(ms){
  const clamped=Math.max(100,Math.min(60000,ms||60000));
  const norm=(Math.log10(clamped)-2)/(Math.log10(60000)-2);
  return (0.38+Math.pow(Math.max(0,norm),1.5)*6.62).toFixed(2)+'s';
 }

 function setLinkState(idx,state,reason){
  const item=linkEls[idx];
  if(!item)return;
  item.link.classList.toggle('ok',state==='ok');
  item.link.classList.toggle('broken',state==='broken');
  item.link.classList.toggle('unknown',state==='unknown');
  item.marker.textContent=state==='ok'?'✓':state==='broken'?'✕':(hasPolled?'?':'…');
  const label=reason||(state==='ok'?'Connected':state==='broken'?'Connection broken':'Status unknown');
  item.link.title=label;
  item.marker.setAttribute('aria-label',label);
 }

 function updatePipelineHealth(targetMs,latest){
  const now=Date.now();
  const issues=[];
  // Link 2: Railway Server <-> Dashboard
  const uiBroken=!opts.isConnected()||(hasPolled&&!serverReachable);
  const uiReason=!opts.isConnected()?'Dashboard disconnected':(lastPollError||'Cannot reach Railway server');
  setLinkState(2,uiBroken?'broken':(hasPolled?'ok':'unknown'),uiBroken?uiReason:(hasPolled?'Dashboard connected to Railway server':'Checking…'));
  nodeEls.ui.box.classList.toggle('err',uiBroken);
  nodeEls.server.box.classList.toggle('err',uiBroken);
  if(uiBroken)issues.push('Railway Server ↔ Dashboard: '+uiReason);

  // Link 1: MQTT / HTTPS <-> Railway Server
  const brokerBroken=!uiBroken&&hasPolled&&mqttState.enabled&&!mqttState.connected;
  const brokerState=uiBroken||!hasPolled?'unknown':(brokerBroken?'broken':'ok');
  const brokerReason=uiBroken?'Cannot check while server is unreachable'
   :brokerBroken?'MQTT subscriber disconnected from broker'
   :(mqttState.enabled?'MQTT broker connected to Railway server':'HTTPS ingest endpoint active');
  setLinkState(1,brokerState,brokerReason);
  nodeEls.transport.box.classList.toggle('err',brokerBroken);
  nodeEls.transport.box.classList.remove('warn');
  if(brokerBroken)issues.push('MQTT Broker ↔ Railway Server: MQTT subscriber disconnected');

  // Link 0: ESP32 Tracker <-> MQTT / HTTPS
  const selected=opts.getDevice()||'';
  const allDevices=typeof opts.getDevices==='function'?(opts.getDevices()||[]):[];
  const devObj=selected?allDevices.find(d=>d.device_id===selected):(allDevices.length===1?allDevices[0]:null);
  const seenMs=devObj&&devObj.last_seen?Date.parse(devObj.last_seen):0;
  const latestMs=Math.max(lastArrivalAt||0, Number.isFinite(seenMs)?seenMs:0);
  const overdueLimit=Math.max(targetMs*3+15000, 20000);
  let deviceBroken=false, deviceReason='';
  if(!uiBroken&&hasPolled){
   if(devObj&&devObj.online===false){
    deviceBroken=true;
    const ageSec=latestMs?Math.round((now-latestMs)/1000):null;
    deviceReason=ageSec!=null?`No upload for ${ageSec<60?ageSec+'s':Math.floor(ageSec/60)+'m '+(ageSec%60)+'s'} (device offline)`:'Device offline';
   }else if(latestMs&&now-latestMs>overdueLimit){
    deviceBroken=true;
    const ageSec=Math.round((now-latestMs)/1000);
    deviceReason=`No packet in ${ageSec<60?ageSec+'s':Math.floor(ageSec/60)+'m '+(ageSec%60)+'s'} (expected ≤ ${formatMs(targetMs)})`;
   }else if(!latestMs&&!allDevices.length){
    deviceBroken=true;
    deviceReason='No device uploads received yet';
   }
  }
  const deviceState=uiBroken||!hasPolled?'unknown':(deviceBroken?'broken':'ok');
  setLinkState(0,deviceState,uiBroken?'Cannot check while server is unreachable':(deviceBroken?deviceReason:'ESP32 tracker reporting on schedule'));
  nodeEls.device.box.classList.toggle('err',deviceBroken);
  if(deviceBroken)issues.push('ESP32 Tracker ↔ '+(mqttState.enabled?'MQTT':'Server')+': '+deviceReason);

  nodeEls.transport.sub.textContent=uiBroken?'Unknown':(mqttState.enabled?(mqttState.connected?'MQTT connected':'MQTT disconnected'):'HTTPS ingest');
  nodeEls.device.sub.textContent=uiBroken?'Unknown':(deviceBroken?'Offline / overdue':(latest?latest.device_id+' · '+formatMs(targetMs):'Waiting for device'));
  nodeEls.server.sub.textContent=uiBroken?'Unreachable':'SQLite ingest OK';
  nodeEls.ui.sub.textContent=uiBroken?'Disconnected':(paused?'Paused':'Polling '+pollMs+' ms');

  // Scale flow animation speed to actual / configured transmission rate & gate downstream of breaks
  const winMs=Math.max(5000,Math.min(60000,targetMs*5));
  const recentSamples=arrivalTimes.filter(s=>now-s.t<=winMs);
  const actualPps=recentSamples.length/(winMs/1000);
  const actualBps=recentSamples.reduce((acc,s)=>acc+(s.bytes||0),0)/(winMs/1000);
  const targetPps=targetMs>0?1000/targetMs:0;
  const effectiveMs=actualPps>0?Math.min(60000,Math.max(100,1000/actualPps)):targetMs;
  const durStr=flowDurationForMs(effectiveMs);
  if(durStr!==lastFlowDur){
   lastFlowDur=durStr;
   pipe.style.setProperty('--flow-dur',durStr);
  }
  const density=effectiveMs<=1500?'density-3':effectiveMs<=6000?'density-2':'density-1';
  pipe.classList.toggle('density-3',density==='density-3');
  pipe.classList.toggle('density-2',density==='density-2');
  pipe.classList.toggle('density-1',density==='density-1');

  const linkStates=[deviceState,brokerState,uiBroken?'broken':(hasPolled?'ok':'unknown')];
  let upstreamOk=true;
  const liveCadence=actualPps>0?formatMs(1000/actualPps)+'/pkt':formatMs(targetMs)+' cfg';
  const hopTags=[
   deviceState==='broken'?'0 B/s':(!hasPolled?'…':(actualPps>0?formatRate(actualPps)+' · '+formatBytesPerSec(actualBps):formatRate(targetPps)+' cfg')),
   brokerState==='broken'?'Broker down':(uiBroken?'?':(!hasPolled?'…':(upstreamOk&&!deviceBroken?liveCadence:'Idle'))),
   uiBroken?'Offline':(!hasPolled?'…':(paused?'Paused':formatMs(pollMs)+' poll'))
  ];
  linkEls.forEach((item,idx)=>{
   const okHere=linkStates[idx]==='ok';
   const flowing=upstreamOk&&okHere&&hasPolled&&!deviceBroken;
   item.link.classList.toggle('flowing',flowing);
   item.link.classList.toggle('paused',flowing&&paused);
   item.rateTag.textContent=hopTags[idx];
   if(!okHere)upstreamOk=false;
  });

  const paceRatio=targetPps>0?Math.min(1.25,actualPps/targetPps):0;
  const pacePct=Math.round(Math.min(100,paceRatio*100));
  const anyBroken=issues.length>0;
  speedTarget.textContent='Target: '+formatRate(targetPps)+' ('+formatMs(targetMs)+')';
  if(anyBroken){
   speedActual.textContent='Transmission halted · 0 pkt/s · 0 B/s';
   speedFill.style.width='0%';
   speedFill.className='pipe-speed-fill err';
  }else if(!hasPolled){
   speedActual.textContent='Measuring transmission speed…';
   speedFill.style.width='0%';
   speedFill.className='pipe-speed-fill';
  }else{
   speedActual.textContent='Speed: '+formatRate(actualPps)+' ('+liveCadence+') · '+formatBytesPerSec(actualBps)+(paused?' (paused)':'');
   speedFill.style.width=Math.max(actualPps>0?8:0,pacePct)+'%';
   speedFill.className='pipe-speed-fill '+(paceRatio>=0.7?'ok':paceRatio>=0.15?'warn':'err');
  }

  if(issues.length){
   pipeDiag.textContent='✕ '+issues.join('  |  ');
   pipeDiag.className='pipe-diag err';
  }else if(!hasPolled){
   pipeDiag.textContent='Checking pipeline connections…';
   pipeDiag.className='pipe-diag';
  }else{
   pipeDiag.textContent='✓ All pipeline connections healthy';
   pipeDiag.className='pipe-diag ok';
  }
 }

 function renderKpis(){
  const now=Date.now();
  arrivalTimes=arrivalTimes.filter(s=>now-s.t<=60000);
  kpiRate.val.textContent=String(arrivalTimes.length);
  const selected=opts.getDevice();
  const targetMs=configs[selected]||Object.values(configs)[0]||60000;
  kpiRate.sub.textContent='Target: '+formatMs(targetMs);
  kpiGap.val.textContent=formatMs(lastGapMs);
  kpiGap.sub.textContent=lastGapMs!=null&&targetMs?Math.round((lastGapMs/targetMs)*100)+'% of target':'Waiting for 2 packets';
  const latest=events[0];
  if(latest&&typeof latest.latency_s==='number'){
   kpiLatency.val.textContent=latest.latency_s.toFixed(1)+' s';
   kpiLatency.sub.textContent=latest.payload_bytes+' B JSON';
  }else{
   kpiLatency.val.textContent='—';kpiLatency.sub.textContent='';
  }
  if(lastArrivalAt){
   const ageSec=(now-lastArrivalAt)/1000;
   kpiLast.val.textContent=ageSec<60?ageSec.toFixed(1)+' s ago':Math.floor(ageSec/60)+'m '+Math.floor(ageSec%60)+'s ago';
   kpiLast.sub.textContent=latest?latest.device_id:'';
  }else{
   kpiLast.val.textContent='—';kpiLast.sub.textContent='No packets yet';
  }
  updatePipelineHealth(targetMs,latest);
 }

 function drawChart(){
  const w=canvas.clientWidth, h=canvas.clientHeight||130;
  if(!w||!h)return;
  const dpr=Math.min(window.devicePixelRatio||1,2);
  if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){
   canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
  }
  const ctx=canvas.getContext('2d');
  ctx.setTransform(dpr,0,0,dpr,0,0);
  ctx.clearRect(0,0,w,h);

  const now=Date.now(), windowMs=60000;
  const padL=34, padR=12, padT=14, padB=22;
  const plotW=w-padL-padR, plotH=h-padT-padB;

  // Grid lines
  ctx.strokeStyle='#24313a';ctx.lineWidth=1;
  ctx.font='11px ui-monospace,monospace';ctx.fillStyle='#8b9da7';ctx.textAlign='center';
  for(let sec=0;sec<=60;sec+=10){
   const x=padL+plotW*(1-sec/60);
   ctx.beginPath();ctx.moveTo(x,padT);ctx.lineTo(x,padT+plotH);ctx.stroke();
   ctx.fillText(sec===0?'now':'-'+sec+'s',x,h-6);
  }
  ctx.beginPath();ctx.moveTo(padL,padT+plotH);ctx.lineTo(padL+plotW,padT+plotH);ctx.stroke();

  // Plot packet arrival spikes in last 60s
  const recent=events.filter(ev=>{
   const t=Date.parse(ev.received_at);
   return Number.isFinite(t)&&now-t<=windowMs;
  });
  let maxLat=5;
  for(const ev of recent)if(typeof ev.latency_s==='number'&&ev.latency_s>maxLat)maxLat=Math.min(60,ev.latency_s);

  ctx.textAlign='right';
  ctx.fillText(Math.round(maxLat)+'s',padL-4,padT+8);
  ctx.fillText('0s',padL-4,padT+plotH);

  for(const ev of recent){
   const t=Date.parse(ev.received_at);
   const age=now-t;
   const x=padL+plotW*(1-age/windowMs);
   const lat=typeof ev.latency_s==='number'?Math.max(0.4,Math.min(maxLat,ev.latency_s)):1;
   const barH=Math.max(12,(lat/maxLat)*plotH);
   const status=ev.gps_signal?.status||'unknown';
   ctx.fillStyle=status==='good'?'#20a878':status==='weak'?'#d58b17':'#718096';
   ctx.fillRect(x-3,padT+plotH-barH,6,barH);
   ctx.fillStyle='#b9ed80';
   ctx.beginPath();ctx.arc(x,padT+plotH-barH,3,0,Math.PI*2);ctx.fill();
  }
  if(!recent.length){
   ctx.fillStyle='#8b9da7';ctx.textAlign='center';
   ctx.fillText('Waiting for incoming packets in the last 60 seconds…',padL+plotW/2,padT+plotH/2);
  }
 }

 function renderBatches(){
  batchList.replaceChildren();
  if(!batches.length){batchList.append(el('span','telemetry-empty','No batches recorded yet.'));return;}
  for(const b of batches.slice(0,6)){
   const chip=el('span','live-batch-chip',`${b.device_id} · ${b.record_count} rec · ${formatTime(b.received_at)}`);
   batchList.append(chip);
  }
 }

 function renderFeed(newIds){
  feedCount.textContent=events.length+' packets shown';
  feedList.replaceChildren();
  if(!events.length){
   feedList.append(el('p','telemetry-empty','No incoming packets yet. Waiting for device uploads…'));
   return;
  }
  for(const ev of events){
   const row=el('div','live-row'+(newIds.has(ev.id)?' flash':''));
   const summary=el('button','live-row-summary');summary.type='button';
   const sig=ev.gps_signal?.status||'unknown';
   const gps=ev.gps||{};
   const badge=el('span','live-sig '+sig,sig==='good'?'GOOD':sig==='weak'?'WEAK':'NO FIX');
   const coord=gps.fix&&typeof gps.latitude==='number'&&typeof gps.longitude==='number'
    ?`${gps.latitude.toFixed(5)}, ${gps.longitude.toFixed(5)}`:'—';
   const sats=gps.satellites!=null?`${gps.satellites} sat`:'—';
   const hdop=gps.hdop!=null?`HDOP ${gps.hdop}`:'';
   const rms=ev.imu&&ev.imu.rms_movement!=null?`RMS ${ev.imu.rms_movement}`:'';
   const delay=typeof ev.latency_s==='number'?`${ev.latency_s.toFixed(1)}s delay`:'';
   summary.append(
    el('span','live-id','#'+ev.id),
    el('span','live-time',formatTime(ev.received_at)),
    el('span','live-dev',ev.device_id),
    badge,
    el('span','live-coord',coord),
    el('span','live-meta',[sats,hdop,rms,delay,ev.payload_bytes+'B'].filter(Boolean).join(' · '))
   );
   const pre=el('pre','live-json',JSON.stringify(ev.payload,null,2));
   pre.hidden=!expandedIds.has(ev.id);
   summary.onclick=()=>{
    if(expandedIds.has(ev.id)){expandedIds.delete(ev.id);pre.hidden=true;}
    else{expandedIds.add(ev.id);pre.hidden=false;}
   };
   row.append(summary,pre);
   feedList.append(row);
  }
 }

 async function poll(){
  if(!active||paused||busy||!opts.isConnected())return;
  const dev=opts.getDevice()||'';
  if(dev!==lastDevice){lastDevice=dev;sinceId=0;events=[];arrivalTimes=[];lastArrivalAt=0;lastGapMs=null;}
  busy=true;
  try{
   const q=new URLSearchParams({since_id:String(sinceId),limit:'40'});
   if(dev)q.set('device_id',dev);
   const r=await fetch('/api/live-feed?'+q.toString(),{headers:opts.getHeaders(),cache:'no-store'});
   if(!r.ok)throw Error('Feed unavailable ('+r.status+')');
   const data=await r.json();
   hasPolled=true;serverReachable=true;lastPollError='';
   mqttState=data.mqtt||mqttState;
   configs=data.configs||configs;
   batches=data.batches||[];
   const incoming=data.events||[];
   const isInitial=sinceId===0;
   if(data.latest_id>sinceId)sinceId=data.latest_id;

   const newIds=new Set();
   if(incoming.length){
    for(const ev of incoming){
     const t=Date.parse(ev.received_at)||Date.now();
     if(!isInitial){
      if(lastArrivalAt&&t>lastArrivalAt)lastGapMs=t-lastArrivalAt;
      arrivalTimes.push({t:Date.now(),bytes:ev.payload_bytes||0});
      newIds.add(ev.id);
     }
     if(t>lastArrivalAt)lastArrivalAt=t;
     events.unshift(ev);
    }
    if(isInitial){
     if(incoming.length>=2){
      const t1=Date.parse(incoming[incoming.length-2].received_at);
      const t2=Date.parse(incoming[incoming.length-1].received_at);
      if(Number.isFinite(t1)&&Number.isFinite(t2)&&t2>t1)lastGapMs=t2-t1;
     }
     const now=Date.now();
     for(const ev of incoming){
      const t=Date.parse(ev.received_at);
      if(Number.isFinite(t)&&now-t<=60000)arrivalTimes.push({t,bytes:ev.payload_bytes||0});
     }
    }
    if(events.length>80)events.length=80;
    if(!isInitial)pulsePipeline();
    renderFeed(newIds);
   }else if(isInitial){
    renderFeed(newIds);
   }
   renderBatches();
   renderKpis();
   drawChart();
   liveBadge.textContent='Live · '+new Date().toLocaleTimeString([],{hour12:false});
   liveBadge.className='live-pill ok';
  }catch(err){
   hasPolled=true;serverReachable=false;lastPollError=err.message;
   liveBadge.textContent=err.message;
   liveBadge.className='live-pill err';
   renderKpis();
  }finally{
   busy=false;
  }
 }

 function restartTimer(){
  if(timer){clearInterval(timer);timer=null;}
  if(active&&!paused)timer=setInterval(poll,pollMs);
 }

 pauseBtn.onclick=()=>{
  paused=!paused;
  pauseBtn.textContent=paused?'Resume feed':'Pause feed';
  liveBadge.textContent=paused?'Paused':'Resuming…';
  liveBadge.className='live-pill'+(paused?' warn':'');
  restartTimer();
  if(!paused)poll();
  renderKpis();
 };
 clearBtn.onclick=()=>{events=[];expandedIds.clear();renderFeed(new Set());drawChart();};
 rateSel.onchange=()=>{pollMs=Number(rateSel.value)||1000;restartTimer();renderKpis();};

 return {
  setActive(isActive){
   active=Boolean(isActive);
   restartTimer();
   if(tickTimer){clearInterval(tickTimer);tickTimer=null;}
   if(active){
    poll();
    tickTimer=setInterval(()=>{renderKpis();drawChart();},250);
   }
  },
  reset(){sinceId=0;events=[];arrivalTimes=[];lastArrivalAt=0;lastGapMs=null;batches=[];hasPolled=false;serverReachable=true;lastPollError='';lastFlowDur='';expandedIds.clear();renderFeed(new Set());renderBatches();renderKpis();drawChart();},
  refresh:poll
 };
}
