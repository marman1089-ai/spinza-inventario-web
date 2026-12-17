const assert=require('node:assert/strict');
const {distance,locate}=require('../app/static/js/closure-location.js');
const shops=[{store:'cam',label:'Camaldoli',latitude:43.76,longitude:11.24},{store:'sf',label:'San Felice',latitude:43.76,longitude:11.25}];
assert(distance(shops[0],shops[1])>750);
const pos=(latitude,longitude,accuracy=10)=>({coords:{latitude,longitude,accuracy}});
assert.equal(locate(pos(43.76,11.24),shops,'sf').store,'cam');
assert.equal(locate(pos(43.76,11.24),shops,'cam'),null);
assert.equal(locate(pos(43.76,11.24,1500),shops,'sf'),null);
assert.equal(locate(pos(44,12),shops,'sf'),null);
assert.equal(locate(pos(43.76,11.24),[shops[0],{...shops[1],longitude:11.2402}],'sf'),null);
assert.equal(locate(pos(43.76,11.24),[],'sf'),null);
console.log('GPS match, correct shop, low precision, distant and overlapping positions passed');

assert.equal(locate(pos(43.761,11.238),shops,'sf').store,'cam');
assert.equal(locate(pos(43.76,11.24,150),shops,'sf').store,'cam');
