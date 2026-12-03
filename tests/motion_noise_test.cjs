const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const context = {window: {}};
vm.createContext(context);
vm.runInContext(fs.readFileSync('static/motion.js', 'utf8'), context);
const activity = context.window.motionActivity;
for (const value of [0, .003, .005, .0095, .0146, .015, -1, NaN, Infinity, null]) {
  assert.equal(activity(value).active, false, `Noise or invalid value ${value}`);
  assert.equal(activity(value).amplitude, 0);
}
assert.equal(activity(.05).active, true);
assert.ok(activity(.05).amplitude < activity(.5).amplitude);
assert.equal(activity(100).amplitude, 16);
console.log('Motion noise and amplitude checks passed');
