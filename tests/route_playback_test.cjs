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
console.log('Playback timeline, seeking and gap checks passed');
