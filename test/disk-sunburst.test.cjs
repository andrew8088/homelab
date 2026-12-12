const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../apps/metrics/disk-sunburst.js'), 'utf8');
const render = new Function('context', source);
function chart(rows) {
  const keys = Object.keys(rows[0] || {});
  return render({panel:{data:{series:rows.length ? [{length:rows.length, fields:keys.map(name=>({name, values:rows.map(r=>r[name])}))}] : []}},
    grafana:{theme:{isDark:true}}});
}
assert.deepEqual(chart([]).series, []);
const root = {id:'directory:/',parent:'',name:'/',path:'/mnt/backup',kind:'directory',bytes:200,last_success:1,age_seconds:60,status:'offline'};
const rows = [root];
for (let i=0;i<20;i++) rows.push({...root,id:'directory:/'+i,parent:root.id,name:'folder'+i,path:'/mnt/backup/'+i,bytes:10});
const result = chart(rows);
assert.equal(result.series[0].type,'sunburst');
assert.equal(result.series[0].data.length,13);
assert.equal(result.series[0].data.reduce((sum,n)=>sum+n.value,0),200);
assert.equal(result.tooltip.renderMode,'richText');
assert.match(result.graphic[0].style.text,/OFFLINE/);
assert.equal(result.series[0].nodeClick,'rootToNode');
// ECharts falls back to the node name for an empty formatter result.
assert.equal(result.series[0].label.formatter({name:'tiny',data:{value:1}}),' ');
assert.match(result.tooltip.formatter({data:result.series[0].data[0]}),/5.00%/);
const aggregated=chart([...rows.slice(0,13),{...root,id:'other:/',parent:root.id,name:'Other (8 branches)',kind:'other',bytes:80}]);
assert.equal(aggregated.series[0].data.filter(n=>n.kind==='other').length,1);
assert.equal(aggregated.series[0].data.reduce((sum,n)=>sum+n.value,0),200);
const chain = [{...root, depth:0}];
for (let depth=1;depth<=10;depth++) chain.push({...root,id:'directory:/'+depth,
  parent:chain[depth-1].id,name:'level'+depth,depth});
const deep = chart(chain).series[0];
assert.equal(deep.levels.length,11); // Includes ECharts' virtual root.
assert.equal(deep.levels[1].r0,'24%');
assert.equal(deep.levels[10].r,'88%');
let node = deep.data[0];
for (let depth=1;depth<=10;depth++) {
  assert.equal(node.name,'level'+depth);
  node=node.children[0];
}
console.log('Sunburst compaction, totals, stale display and tooltip checks passed');
