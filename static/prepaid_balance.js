(() => {
  const button=document.getElementById('balance-check');if(!button)return;
  const status=document.getElementById('balance-status'),values=document.getElementById('balance-values');
  const replies=document.getElementById('balance-replies'),previous=document.getElementById('balance-previous');
  let busy=false,shownDevice='',timer;
  const labels={timeout:'Operator query timed out',command_failed:'Modem rejected query',no_response:'No readable operator reply',unsupported_provider:'Operator not supported',network_unavailable:'Cellular network unavailable',interaction_required:'Operator requested menu interaction',unsupported_encoding:'Unreadable operator encoding',network_error:'Operator query failed',unparsed_response:'Balance not confirmed'};
  const headers=()=>typeof publicDemo!=='undefined'&&publicDemo?{}:{'X-API-Key':typeof key!=='undefined'?key:''};
  const device=()=>document.getElementById('device')?.value||'';
  const time=t=>t?new Date(t).toLocaleString():'Not checked';
  function render(data){
    const latest=data.latest;shownDevice=data.device_id;values.replaceChildren();replies.textContent='';previous.textContent='';
    if(!latest){status.textContent=data.device_id+' · Not checked yet';return;}
    status.textContent=latest.status==='requested'?'Check requested · waiting for the device (up to 2 minutes)':latest.status==='timeout'?'Check timed out · no new balance confirmed':data.device_id+' · Reply received '+time(latest.received_at)+(Date.now()-Date.parse(latest.received_at)>900000?' · older reading':'');
    if(latest.result){
      for(const [kind,name] of [['airtime','Airtime'],['data','Data bundle']]){
        const v=latest.result[kind],dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=name;
        dd.textContent=v.confirmed?(v.no_active_bundle?'No active data bundle':v.amounts.map(a=>a.value+' '+a.unit).join(' · ')):'Unknown · '+(labels[v.status]||'No confirmed balance');
        values.append(dt,dd);
        replies.textContent+=name+': '+(v.text||labels[v.status]||v.status)+'\n\n';
      }
    }
    if(data.last_confirmed&&data.last_confirmed.request_id!==latest.request_id){
      const r=data.last_confirmed;
      previous.textContent='Last confirmed reply received '+time(r.received_at)+' (older reading): '+['airtime','data'].flatMap(k=>r.result[k].confirmed?[k+': '+(r.result[k].no_active_bundle?'No active bundle':r.result[k].amounts.map(a=>a.value+' '+a.unit).join(' · '))]:[]).join('; ');
    }
  }
  async function refresh(){
    if(busy)return;
    const id=device();
    try{
      const response=await fetch('/api/balance?'+new URLSearchParams(id?{device_id:id}:{}),{headers:headers(),cache:'no-store'});
      const data=await response.json();if(!response.ok){status.textContent=data.error;return;}render(data);
    }catch(e){status.textContent='Balance status unavailable · '+e.message;}
  }
  button.onclick=async()=>{
    if(busy)return;busy=true;button.disabled=true;status.textContent='Requesting a read-only balance check…';
    try{
      const id=device()||shownDevice;
      const response=await fetch('/api/balance',{method:'POST',headers:{...headers(),'Content-Type':'application/json'},body:JSON.stringify({device_id:id})});
      const data=await response.json();if(!response.ok)throw Error(data.error||'Could not request balance');
      status.textContent=data.mqtt_pushed?'Request sent · waiting for the operator reply':'Queued · waiting for the tracker to reconnect';
    }catch(e){status.textContent=e.message;}
    finally{busy=false;button.disabled=false;clearTimeout(timer);timer=setTimeout(refresh,3000);}
  };
  setInterval(refresh,10000);refresh();
})();
