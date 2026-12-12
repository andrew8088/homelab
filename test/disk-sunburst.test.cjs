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
console.log('Sunburst compaction, totals, stale display and tooltip checks passed');
