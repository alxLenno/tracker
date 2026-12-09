const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const context={window:{}};vm.createContext(context);
vm.runInContext(fs.readFileSync('static/route_playback.js','utf8'),context);
const timeline=context.window.RouteTimeline;
const points=[0,60,120].map((t,i)=>({id:i,received_at:new Date(t*1000).toISOString(),latitude:i,longitude:i,route_break:i===0||i===2}));
assert.equal(timeline.indexAt(points,-1),-1);
assert.equal(timeline.indexAt(points,30000),0); // No invented midpoint.
assert.equal(timeline.indexAt(points,60000),1);
assert.equal(timeline.indexAt(points,999999),2);
assert.equal(timeline.indexAt([],0),-1);
assert.equal(timeline.segments(points,2).length,2); // No line over a gap.
assert.equal(timeline.segments(points,-1).length,0);
const sigTrack=[
  {t:'2026-12-09T10:00:00Z',status:'good',lat:-1.29,lon:36.82,count:1},
  {t:'2026-12-09T10:01:00Z',status:'weak',lat:-1.291,lon:36.821,count:1},
  {t:'2026-12-09T10:02:00Z',status:'no_fix',lat:null,lon:null,count:3},
  {t:'2026-12-09T10:03:00Z',status:'good',lat:-1.292,lon:36.822,count:1}
];
const mid=timeline.signalSegments(sigTrack,Date.parse('2026-12-09T10:02:30Z'));
assert.equal(mid.lastStatus,'no_fix');
assert.equal(mid.dropouts.length,1);
const full=timeline.signalSegments(sigTrack,Date.parse('2026-12-09T10:05:00Z'));
assert.deepEqual(Array.from(full.segs,s=>s.status),['good','weak','no_fix','good']);
assert.equal(full.lastStatus,'good');
console.log('Playback timeline, seeking and gap checks passed');
