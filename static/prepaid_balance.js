(() => {
  const button=document.getElementById('balance-check');if(!button)return;
  const status=document.getElementById('balance-status'),values=document.getElementById('balance-values');
  const replies=document.getElementById('balance-replies'),previous=document.getElementById('balance-previous');
  const providerEl=document.getElementById('balance-provider');
  const stagesEl=document.getElementById('diag-stages'),powerEl=document.getElementById('diag-power'),scopeEl=document.getElementById('diag-scope');
  let busy=false,shownDevice='',timer;
  const labels={
    timeout:'Operator query timed out',
    command_failed:'Modem rejected query',
    no_response:'No readable operator reply',
    unsupported_provider:'Operator not supported',
    network_unavailable:'Cellular network unavailable',
    interaction_required:'Operator requested menu interaction',
    unsupported_encoding:'Unreadable operator encoding',
    network_error:'Operator query failed',
    unparsed_response:'Balance not confirmed'
  };
  const headers=()=>typeof publicDemo!=='undefined'&&publicDemo?{}:{'X-API-Key':typeof key!=='undefined'?key:''};
  const device=()=>document.getElementById('device')?.value||'';
  const time=t=>t?new Date(t).toLocaleString():'Not checked';
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};

  function formatAmount(a){
    if(a.unit==='KES')return 'KES '+Number(a.value).toFixed(2);
    const num=Number(a.value);
    const clean=Number.isInteger(num)?String(num):String(Number(num.toFixed(2)));
    return clean+' '+a.unit;
  }

  function cardTone(kind,v){
    if(!v||!v.confirmed)return 'warn';
    if(kind==='data'){
      if(v.no_active_bundle)return 'err';
      const mb=v.amounts.reduce((acc,a)=>acc+(a.unit==='GB'?a.value*1024:a.unit==='MB'?a.value:a.unit==='KB'?a.value/1024:0),0);
      return mb<=0?'err':mb<50?'warn':'ok';
    }
    const kes=v.amounts[0]?.value??0;
    return kes<=0?'err':kes<5?'warn':'ok';
  }

  function renderCard(kind,name,v){
    const tone=cardTone(kind,v);
    const card=el('article','sim-card '+tone);
    const top=el('div','sim-card-top');
    const badgeText=v.confirmed?(v.no_active_bundle?'No active bundle':'Confirmed'):(labels[v.status]||'Unconfirmed');
    top.append(el('span','sim-card-eyebrow',name),el('span','sim-badge '+tone,badgeText));

    const mainText=v.confirmed
      ?(v.no_active_bundle?'0 MB':v.amounts.map(formatAmount).join(' · '))
      :'Unknown';
    const amount=el('div','sim-amount'+(v.confirmed?'':' muted'),mainText);
    card.append(top,amount);

    const facts=[];
    if(v.expiry)facts.push(['Expiry',v.expiry]);
    if(v.tariff)facts.push(['Tariff',v.tariff]);
    if(Array.isArray(v.buckets)){
      for(const b of v.buckets){
        if(!facts.some(([k,val])=>k.toLowerCase()===b.label.toLowerCase()||val===b.value)){
          facts.push([b.label,b.value]);
        }
      }
    }
    if(!v.confirmed){
      facts.push(['Status',labels[v.status]||'No confirmed balance']);
    }
    if(facts.length){
      const dl=el('dl','sim-facts');
      for(const [k,val] of facts){
        dl.append(el('dt','',k),el('dd','',val));
      }
      card.append(dl);
    }
    return card;
  }

  function shortTime(t){
    if(!t)return '';
    const d=new Date(t);
    return Number.isNaN(d.getTime())?'':d.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
  }

  function renderDiagnostics(diag){
    if(!stagesEl||!powerEl)return;
    stagesEl.replaceChildren();powerEl.replaceChildren();
    if(!diag){return;}
    if(scopeEl){
      scopeEl.textContent=diag.last_known_only
        ?'Tracker offline — modem stages show last known readings (live offline diagnostics require USB / OLED)'
        :'Live cloud status · modem hardware metrics refresh on each balance / diagnostic check';
    }
    const icons={ok:'✓',warn:'!',err:'✕',unknown:'•'};
    for(const st of (diag.stages||[])){
      const box=el('div','sim-stage '+(st.state||'unknown'));
      const top=el('div','sim-stage-top');
      top.append(el('span','sim-stage-name',st.label),el('span','sim-stage-dot',icons[st.state]||'•'));
      const tsParts=[];
      if(st.last_known)tsParts.push('Last known');
      if(st.timestamp)tsParts.push(shortTime(st.timestamp));
      box.append(top,el('div','sim-stage-detail',st.detail||'—'),el('div','sim-stage-ts',tsParts.join(' · ')||'No timestamp yet'));
      stagesEl.append(box);
    }
    const m=diag.modem||{};
    const makeTile=(title,val,note,badge=null,bars=null)=>{
      const card=el('div','sim-power-card');
      const top=el('div','sim-power-top');
      top.append(el('small','',title));
      if(badge)top.append(el('span','sim-badge '+badge.tone,badge.text));
      const valRow=el('div','sim-power-val');
      if(bars){
        const bWrap=el('span','sim-bars '+bars.tone);
        bWrap.setAttribute('aria-label',bars.count+' of 4 signal bars');
        for(let i=1;i<=4;i++){const bar=document.createElement('i');if(i<=bars.count)bar.className='on';bWrap.append(bar);}
        valRow.append(bWrap);
      }
      valRow.append(el('strong','',val));
      card.append(top,valRow,el('span','',note));
      powerEl.append(card);
    };
    if(m.supply_mv!=null){
      const vTone=m.supply_mv<3500?'err':(m.supply_mv<3750||m.supply_mv>4400?'warn':'ok');
      const vLbl=m.supply_mv<3500?'Critical':m.supply_mv<3750?'Low':m.supply_mv>4400?'High':'Healthy';
      makeTile('Modem supply',(m.supply_mv/1000).toFixed(2)+' V',
        (diag.last_known_only?'Last known · ':'')+m.supply_mv+' mV at SIM800L rail (AT+CBC)',{tone:vTone,text:vLbl});
    }
    if(m.rssi_dbm!=null){
      const csq=m.csq??0;
      const sigBars=m.signal_bars!=null?m.signal_bars:(csq>=20?4:csq>=15?3:csq>=10?2:csq>=1?1:0);
      const sigLbl=m.signal_label||(csq>=20?'Excellent':csq>=15?'Good':csq>=10?'Fair':csq>=1?'Weak':'No signal');
      const sigTone=sigBars>=3?'ok':sigBars===2?'warn':'err';
      makeTile('Cellular signal',sigLbl+' · '+m.rssi_dbm+' dBm',
        (m.operator?m.operator+' · ':'')+sigBars+'/4 bars · CSQ '+csq+'/31',{tone:sigTone,text:sigLbl},{count:sigBars,tone:sigTone});
    }
    if(m.mqtt_session!=null||m.tx_bytes!=null){
      const kb=m.tx_bytes!=null?((m.tx_bytes+(m.rx_bytes||0))/1024).toFixed(1)+' KB TLS':'Session #'+m.mqtt_session;
      makeTile('MQTT session & traffic',m.mqtt_session!=null?'Session #'+m.mqtt_session:kb,
        (m.tx_bytes!=null?'TX '+(m.tx_bytes/1024).toFixed(1)+' KB · RX '+((m.rx_bytes||0)/1024).toFixed(1)+' KB':'')+(m.last_upload_ms?' · Last TX '+m.last_upload_ms+' ms':''),
        {tone:diag.online?'ok':'warn',text:diag.online?'Active':'Idle'});
    }
    if(m.uptime_ms!=null){
      const mins=Math.floor(m.uptime_ms/60000), hrs=Math.floor(mins/60);
      const up=hrs>0?hrs+'h '+(mins%60)+'m':mins+' min';
      makeTile('Modem uptime',up,(m.uart_baud?m.uart_baud+' baud UART · ':'')+(diag.online?'Tracker online':'Last known before disconnect'));
    }
    powerEl.hidden=!powerEl.childElementCount;
  }

  function render(data){
    const latest=data.latest;shownDevice=data.device_id;
    values.replaceChildren();replies.replaceChildren();previous.textContent='';
    renderDiagnostics(data.diagnostics);
    if(providerEl){
      const prov=latest?.result?.provider;
      if(prov&&prov!=='unknown'){providerEl.textContent=prov;providerEl.hidden=false;}
      else providerEl.hidden=true;
    }
    if(!latest){
      status.textContent=data.device_id+' · Not checked yet';
      status.className='sim-status-pill';
      return;
    }
    const stale=latest.received_at&&Date.now()-Date.parse(latest.received_at)>900000;
    if(latest.status==='requested'){
      status.textContent=data.device_id+' · Check requested — waiting for device (up to 2 min)';
      status.className='sim-status-pill warn';
    }else if(latest.status==='timeout'){
      status.textContent=data.device_id+' · Check timed out — no new balance confirmed';
      status.className='sim-status-pill err';
    }else{
      status.textContent=data.device_id+' · Updated '+time(latest.received_at)+(stale?' · older reading':'');
      status.className='sim-status-pill '+(stale?'warn':'ok');
    }
    if(latest.result){
      for(const [kind,name] of [['airtime','Airtime'],['data','Data bundle']]){
        const v=latest.result[kind];
        if(!v)continue;
        values.append(renderCard(kind,name,v));
        const box=el('div','sim-raw-box');
        box.append(el('h3','',name+' USSD reply'),el('pre','',v.text||labels[v.status]||v.status));
        replies.append(box);
      }
    }
    if(data.last_confirmed&&data.last_confirmed.request_id!==latest.request_id){
      const r=data.last_confirmed;
      const summary=['airtime','data'].flatMap(k=>{
        const item=r.result?.[k];
        if(!item?.confirmed)return [];
        return [(k==='airtime'?'Airtime':'Data')+': '+(item.no_active_bundle?'No active bundle':item.amounts.map(formatAmount).join(' · '))];
      }).join(' · ');
      previous.textContent='Last confirmed reply ('+time(r.received_at)+'): '+summary;
    }
  }

  async function refresh(){
    if(busy)return;
    const id=device();
    try{
      const response=await fetch('/api/balance?'+new URLSearchParams(id?{device_id:id}:{}),{headers:headers(),cache:'no-store'});
      const data=await response.json();if(!response.ok){status.textContent=data.error;status.className='sim-status-pill err';return;}render(data);
    }catch(e){status.textContent='Balance status unavailable · '+e.message;status.className='sim-status-pill err';}
  }
  button.onclick=async()=>{
    if(busy)return;busy=true;button.disabled=true;
    status.textContent='Requesting a read-only balance check…';status.className='sim-status-pill warn';
    try{
      const id=device()||shownDevice;
      const response=await fetch('/api/balance',{method:'POST',headers:{...headers(),'Content-Type':'application/json'},body:JSON.stringify({device_id:id})});
      const data=await response.json();if(!response.ok)throw Error(data.error||'Could not request balance');
      status.textContent=data.mqtt_pushed?'Request sent · waiting for the operator reply':'Queued · waiting for the tracker to reconnect';
    }catch(e){status.textContent=e.message;status.className='sim-status-pill err';}
    finally{busy=false;button.disabled=false;clearTimeout(timer);timer=setTimeout(refresh,3000);}
  };
  setInterval(refresh,10000);refresh();
})();
