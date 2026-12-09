/* Route bookmarks stay in this browser; the server retains the GPS readings. */
window.RouteTimeline = {
  indexAt(points, time) {
    let lo=0, hi=points.length;
    while(lo<hi){const mid=(lo+hi)>>>1;if(Date.parse(points[mid].received_at)<=time)lo=mid+1;else hi=mid;}
    return lo-1;
  },
  segments(points, through) {
    const result=[];
    for(let i=0;i<=through;i++){
      const p=points[i];if(!result.length||p.route_break)result.push([]);
      result[result.length-1].push([p.latitude,p.longitude]);
    }
    return result;
  },
  signalSegments(track, cursor, priorCoord=null) {
    const segs=[], dropouts=[];
    let prev=priorCoord?{lat:priorCoord[0],lon:priorCoord[1]}:null, cur=null, pendingDropout=null, lastStatus=null, lastTime=null, usedPrior=false;
    for(const item of track||[]){
      const t=Date.parse(item.t);
      if(!Number.isFinite(t)||t>cursor)break;
      lastStatus=item.status;lastTime=item.end_t||item.t;
      if(item.status==='no_fix'){
        if(pendingDropout){pendingDropout.end_t=item.end_t||item.t;pendingDropout.count+=(item.count||1);}
        else pendingDropout={start_t:item.t,end_t:item.end_t||item.t,count:item.count||1,entry:prev?[prev.lat,prev.lon]:null};
        cur=null;continue;
      }
      if(item.lat==null||item.lon==null)continue;
      const c=[item.lat,item.lon];
      if(pendingDropout){
        if(pendingDropout.entry&&Math.hypot(pendingDropout.entry[0]-c[0],pendingDropout.entry[1]-c[1])>=0.0002){
          segs.push({status:'no_fix',coords:[pendingDropout.entry,c],count:pendingDropout.count});
          dropouts.push({lat:pendingDropout.entry[0],lon:pendingDropout.entry[1],count:pendingDropout.count});
        }
        pendingDropout=null;
        usedPrior=true;
      }
      if(!cur||cur.status!==item.status){
        const coords=[];
        if(prev&&usedPrior&&(!segs.length||segs[segs.length-1].status!=='no_fix'))coords.push([prev.lat,prev.lon]);
        coords.push(c);
        cur={status:item.status,coords};
        segs.push(cur);
      }else cur.coords.push(c);
      prev=item;
      usedPrior=true;
    }
    if(pendingDropout&&pendingDropout.entry){
      dropouts.push({lat:pendingDropout.entry[0],lon:pendingDropout.entry[1],count:pendingDropout.count});
    }
    return {segs,dropouts,lastCoord:prev?[prev.lat,prev.lon]:null,lastStatus,lastTime};
  }
};
window.createRoutePlayback = function ({map,L,getDevice,getHeaders,isConnected,onMode,notice,follow}) {
  const $=id=>document.getElementById(id), storeKey='tracker-route-recordings-v1';
  let sessions=[], selected='', active=false, playing=false, cursor=0, start=0, end=0;
  let data=null, requestVersion=0, lastTick=performance.now(), lastIndex=-2, marker=null, trail=null;
  const group=L.featureGroup();
  try {
    const saved=JSON.parse(localStorage.getItem(storeKey)||'[]');
    if(Array.isArray(saved))sessions=saved.filter(s=>s&&typeof s.id==='string'&&typeof s.name==='string'&&
      typeof s.device_id==='string'&&Number.isFinite(Date.parse(s.start))&&
      (s.end===null||Number.isFinite(Date.parse(s.end))&&Date.parse(s.end)>=Date.parse(s.start))).slice(0,200);
  } catch (_) { $('record-status').textContent='Saved recordings could not be read from this browser.'; }
  const current=()=>sessions.find(s=>s.end===null);
  function save(){
    try{localStorage.setItem(storeKey,JSON.stringify(sessions));return true;}
    catch(_){$('record-status').textContent='Browser storage is unavailable. This recording cannot be saved.';return false;}
  }
  function list(){
    $('route-sessions').replaceChildren();
    const live=document.createElement('option');live.value='';live.textContent='Live map';$('route-sessions').append(live);
    for(const s of [...sessions].reverse()){
      const option=document.createElement('option');option.value=s.id;
      option.textContent=s.name+' · '+s.device_id+(s.end?'':' · recording');$('route-sessions').append(option);
    }
    $('route-sessions').value=selected;
    $('record-start').disabled=!!current();$('record-stop').disabled=!current();
  }
  function pause(){playing=false;$('route-play').textContent='Play';}
  function status(text){$('playback-status').textContent=text;}
  function showLive(){
    requestVersion++;pause();selected='';active=false;data=null;map.removeLayer(group);
    $('route-sessions').value='';$('playback-controls').hidden=true;
    onMode(false);list();
  }
  const SIGNAL_COLORS={good:'#20a878',weak:'#f59e0b',no_fix:'#ef4444',unknown:'#64748b'};
  const SIGNAL_LABELS={good:'Strong GPS fix',weak:'Weak GPS fix',no_fix:'No GPS fix',unknown:'GPS quality unknown'};
  function render(force=false){
    if(!active||!data)return;
    const track=Array.isArray(data.signal_track)&&data.signal_track.length?data.signal_track:null;
    $('route-seek').max=Math.max(1,end-start);$('route-seek').value=Math.max(0,cursor-start);
    $('route-clock').textContent=new Date(cursor).toLocaleString();
    if(track){
      const key=track.findIndex(item=>Date.parse(item.t)>cursor);
      const index=key===-1?track.length-1:key-1;
      const prior=data.prior_position?[data.prior_position.latitude,data.prior_position.longitude]:null;
      const state=window.RouteTimeline.signalSegments(track,cursor,prior);
      if(force||index!==lastIndex){
        if(trail)trail.clearLayers();else trail=L.layerGroup().addTo(group);
        for(const seg of state.segs){
          const color=SIGNAL_COLORS[seg.status]||SIGNAL_COLORS.unknown;
          if(seg.coords.length===1)L.circleMarker(seg.coords[0],{radius:4,color,weight:1.5,fillColor:color,fillOpacity:.9}).addTo(trail);
          else L.polyline(seg.coords,{color,weight:seg.status==='no_fix'?3.5:4.5,opacity:.9,dashArray:seg.status==='no_fix'?'7 7':null}).addTo(trail);
        }
        for(const d of state.dropouts){
          L.circleMarker([d.lat,d.lon],{radius:5,color:'#fff',weight:1.5,fillColor:'#ef4444',fillOpacity:.95}).addTo(trail);
        }
        if(state.lastCoord){
          const color=SIGNAL_COLORS[state.lastStatus]||SIGNAL_COLORS.unknown;
          if(!marker){marker=L.circleMarker(state.lastCoord,{radius:9,color:'#fff',weight:3,fillColor:color,fillOpacity:1}).addTo(group);}
          else{marker.setLatLng(state.lastCoord);marker.setStyle({fillColor:color});}
          const tip=document.createElement('span');tip.textContent=(SIGNAL_LABELS[state.lastStatus]||'Recorded GPS')+' · '+new Date(state.lastTime||cursor).toLocaleString();marker.bindTooltip(tip);
          if(follow()&&index!==lastIndex)map.panTo(state.lastCoord);
        }else if(marker){group.removeLayer(marker);marker=null;}
        lastIndex=index;
      }
      notice('Playback · '+new Date(cursor).toLocaleString()+(state.lastStatus?' · '+(SIGNAL_LABELS[state.lastStatus]||state.lastStatus):' · no GPS data yet'));
      return;
    }
    const points=data.points, index=window.RouteTimeline.indexAt(points,cursor);
    if(force||index!==lastIndex){
      const segments=window.RouteTimeline.segments(points,index);
      if(trail&&trail.setLatLngs)trail.setLatLngs(segments);else{if(trail)group.removeLayer(trail);trail=L.polyline(segments,{color:'#20a878',weight:4,opacity:.85}).addTo(group);}
      if(index>=0){
        const p=points[index];
        if(!marker){marker=L.circleMarker([p.latitude,p.longitude],{radius:9,color:'#fff',weight:3,fillColor:'#20a878',fillOpacity:1}).addTo(group);}
        else marker.setLatLng([p.latitude,p.longitude]);
        const tip=document.createElement('span');tip.textContent='Strong GPS fix · '+new Date(p.received_at).toLocaleString();marker.bindTooltip(tip);
        if(follow()&&index!==lastIndex)map.panTo([p.latitude,p.longitude]);
      }else if(marker){group.removeLayer(marker);marker=null;}
      lastIndex=index;
    }
    notice('Playback · '+new Date(cursor).toLocaleString()+(index<0?' · no GPS fix yet':' · recorded GPS fixes'));
  }
  function fit(){
    const coords=(data?.signal_track||[]).filter(s=>s.lat!=null&&s.lon!=null).map(s=>[s.lat,s.lon]);
    const pts=coords.length?coords:(data?.points||[]).map(p=>[p.latitude,p.longitude]);
    if(pts.length)map.fitBounds(L.latLngBounds(pts),{padding:[40,40],maxZoom:17});
  }
  async function load(id, preserve=false){
    const session=sessions.find(s=>s.id===id);if(!session){showLive();return;}
    if(!isConnected()){status('Connect before loading a recording.');return;}
    const version=++requestVersion;
    if(!preserve){pause();data=null;cursor=Date.parse(session.start);lastIndex=-2;marker=trail=null;group.clearLayers();}
    selected=id;active=true;group.addTo(map);$('route-sessions').value=id;$('playback-controls').hidden=false;
    $('route-play').disabled=!data?.points.length;
    onMode(true);notice('Loading recorded route…');
    const until=session.end||new Date().toISOString();
    const query=new URLSearchParams({device_id:session.device_id,start:session.start,end:until});
    try{
      const response=await fetch('/api/route-history?'+query,{headers:getHeaders(),cache:'no-store'});
      if(!response.ok)throw Error('Could not load route ('+response.status+').');
      const result=await response.json();if(version!==requestVersion)return;
      data=result;start=Date.parse(session.start);end=Date.parse(until);cursor=Math.max(start,Math.min(end,cursor));
      const uploaded=Date.parse(result.latest_sample_at);
      let message=result.points.length+' accepted GPS fix(es). ';
      if(result.truncated)message+='History limit reached; choose a shorter time window. ';
      if(!result.points.length)message+='No accepted GPS fixes in this period. ';
      if(!Number.isFinite(uploaded)||uploaded<end-60000)message+='Waiting for later uploads; reload after the next batch. ';
      if(result.points.some(p=>p.time_estimated))message+='Some times use upload time or clock estimates. ';
      message+='Playback steps between measured fixes; gaps are not interpolated.';
      status(message);$('route-play').disabled=!(result.points.length||(result.signal_track&&result.signal_track.length));render(true);if(!preserve)fit();
    }catch(error){if(version===requestVersion){status(error.message);notice('Playback unavailable · return to live or reload');}}
  }
  $('record-start').onclick=()=>{
    const device=getDevice();if(!device||!isConnected()){$('record-status').textContent='Select one device before recording.';return;}
    if(current())return;
    if(sessions.length>=200){$('record-status').textContent='Recording list is full. Remove an old recording first.';return;}
    const session={id:crypto.randomUUID(),name:$('record-name').value.trim().slice(0,80)||'Route '+new Date().toLocaleString(),
      device_id:device,start:new Date().toISOString(),end:null};
    sessions.push(session);if(!save()){sessions.pop();return;}
    $('record-name').value='';list();$('record-status').textContent='Recording '+device+' · start time saved.';
  };
  $('record-stop').onclick=()=>{
    const s=current();if(!s)return;
    s.end=new Date(Math.max(Date.now(),Date.parse(s.start))).toISOString();
    if(!save()){s.end=null;return;}
    $('record-status').textContent='Recording stopped. Late batches can still fill this period.';
    list();load(s.id);
  };
  $('route-sessions').onchange=()=>load($('route-sessions').value);
  $('route-play').onclick=()=>{
    if(!data?.points.length)return;
    if(playing){pause();return;}
    if(cursor>=end)cursor=start;
    playing=true;lastTick=performance.now();$('route-play').textContent='Pause';
  };
  $('route-stop').onclick=()=>{pause();cursor=start;render(true);};
  $('route-live').onclick=showLive;
  $('route-reload').onclick=()=>{if(selected)load(selected,true);};
  $('route-seek').oninput=()=>{pause();cursor=start+Number($('route-seek').value);render();};
  $('route-remove').onclick=()=>{
    const s=sessions.find(s=>s.id===selected);if(!s||s.end===null){status('Stop the recording before removing it.');return;}
    const previous=sessions;sessions=sessions.filter(item=>item.id!==s.id);
    if(!save()){sessions=previous;return;}showLive();$('record-status').textContent='Recording bookmark removed. Tracker readings are preserved.';
  };
  // Optional past time windows can be saved and replayed without waiting to record.
  $('route-open-range').onclick=()=>{
    const device=getDevice(), a=new Date($('route-from').value), b=new Date($('route-to').value);
    if(!device||!Number.isFinite(a.getTime())||!Number.isFinite(b.getTime())||a>b){status('Select one device and a valid start/end time.');return;}
    if(sessions.length>=200){status('Recording list is full. Remove an old recording first.');return;}
    const s={id:crypto.randomUUID(),name:'Saved range · '+a.toLocaleString(),device_id:device,start:a.toISOString(),end:b.toISOString()};
    sessions.push(s);if(!save()){sessions.pop();return;}list();load(s.id);
  };
  setInterval(()=>{
    const now=performance.now(), elapsed=Math.max(0,Math.min(1000,now-lastTick));lastTick=now;
    if(playing&&active&&data){cursor=Math.min(end,cursor+elapsed*Number($('route-speed').value));render();if(cursor>=end)pause();}
  },100);
  setInterval(()=>{
    const s=current();if(s){$('record-status').textContent='Recording '+s.device_id+' · '+Math.max(0,Math.floor((Date.now()-Date.parse(s.start))/1000))+' s · saved on this browser.';}
  },1000);
  setInterval(()=>{if(selected&&!playing&&isConnected())load(selected,true);},60000);
  list();
  if(current())$('record-status').textContent='Recording window restored. Stop whenever you want.';
  return {get active(){return active;}, fit, live:showLive, getSession:()=>sessions.find(s=>s.id===selected)||null};
};
