// Business Charts function. Regenerate disks.json with build-disk-dashboard.py.
const frame = context.panel.data.series[0];
const rows = frame ? Array.from({ length: frame.length }, (_, i) =>
  Object.fromEntries(frame.fields.map(f => [f.name, f.values[i]]))) : [];
const root = rows.find(r => !r.parent);
const text = context.grafana.theme.isDark ? '#d8d9df' : '#202226';
const muted = context.grafana.theme.isDark ? '#a6adb8' : '#59616f';
const bytes = value => {
  if (!Number.isFinite(Number(value))) return '—';
  let number = Number(value), unit = 0;
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  while (Math.abs(number) >= 1024 && unit < units.length - 1) { number /= 1024; unit++; }
  return `${number.toFixed(unit ? 1 : 0)} ${units[unit]}`;
};
if (!root || !root.last_success) return {
  graphic: [{type:'text', left:'center', top:'middle', style:{text:'Awaiting first successful scan', fill:muted, fontSize:14}}],
  series: []
};
const nodes = new Map(rows.map(r => [r.id, {...r, value:Number(r.bytes), children:[]} ]));
for (const node of nodes.values()) if (node.parent && nodes.has(node.parent)) nodes.get(node.parent).children.push(node);
const palette = ['#5794f2', '#73bf69', '#ff9830', '#b877d9', '#56c2c9', '#f2495c', '#e0b400', '#8e9ff5'];
const color = name => {
  let hash = 0;
  for (const ch of name) hash = ((hash * 31) + ch.codePointAt(0)) >>> 0;
  return palette[hash % palette.length];
};
function compact(node) {
  const chosen = node.kind === 'shared' ? '#8c8f99' : node.kind === 'contents' ? '#59616f' : color(node.name);
  const sorted = node.children.filter(n => n.value > 0).sort((a,b) => b.value - a.value || a.name.localeCompare(b.name));
  if (sorted.some(n => n.kind === 'other')) return {name:node.name, path:node.path, value:node.value,
    kind:node.kind, shared_bytes:node.shared_bytes, itemStyle:{color:chosen}, children:sorted.map(compact)};
  const shown = sorted.slice(0, 12);
  if (sorted.length > 12) shown.push({name:`Other (${sorted.length - 12} branches)`, path:node.path,
    value:sorted.slice(12).reduce((sum,n) => sum+n.value,0), kind:'other', children:[]});
  return {name:node.name, path:node.path, value:node.value, kind:node.kind,
    shared_bytes:node.shared_bytes, itemStyle:{color:chosen},
    children:shown.map(child => compact(child))};
}
const tree = nodes.get(root.id).children.filter(n => n.value > 0)
  .sort((a,b) => b.value-a.value || a.name.localeCompare(b.name));
// Bound the first ring too; the exact unabridged directory rows remain in the table.
const precomputed = tree.some(n => n.kind === 'other');
const visible = (precomputed ? tree : tree.slice(0,12)).map(n => compact(n));
if (!precomputed && tree.length > 12) visible.push({name:`Other (${tree.length-12} branches)`, path:root.path,
  value:tree.slice(12).reduce((sum,n)=>sum+n.value,0), kind:'other', itemStyle:{color:'#6e7685'}});
const status = root.status === 'ok' ? 'Hourly snapshot' : `${root.status.toUpperCase()} · showing last successful scan`;
const age = Math.floor(Number(root.age_seconds) / 60);
const depth = Math.max(1, Math.min(10, rows.reduce((max, row) => Math.max(max, Number(row.depth) || 0), 0)));
const levels = [{}, ...Array.from({length:depth}, (_, index) => ({
  r0:`${24 + 64 * index / depth}%`, r:`${24 + 64 * (index + 1) / depth}%`
}))];
return {
  backgroundColor:'transparent', animation:false,
  tooltip:{trigger:'item', renderMode:'richText', confine:true, formatter:p => {
    const d=p.data;
    return `${d.path}\n${d.name}\n${bytes(d.value)} · ${(100*d.value/root.bytes).toFixed(2)}% of directory allocation` +
      (d.kind==='shared' ? '\nShared across hard links; counted once' : '') +
      (d.kind==='directory' && d.shared_bytes ? `\nIncludes ${bytes(d.shared_bytes)} shared here` : '');
  }},
  graphic:[
    {type:'text', left:'center', top:8, style:{text:status, fill:root.status==='ok'?muted:'#ff9830', fontSize:12}},
    {type:'text', left:'center', top:'47%', silent:true, style:{text:bytes(root.bytes), fill:text, fontSize:19, fontWeight:600}},
    {type:'text', left:'center', bottom:24, silent:true, style:{text:`${bytes(root.available_bytes)} available · ${age} min old`, fill:muted, fontSize:12}},
    {type:'text', left:'center', bottom:6, silent:true, style:{text:'Click a directory to zoom · center to return', fill:muted, fontSize:11}}
  ],
  series:[{type:'sunburst', data:visible, center:['50%','49%'], radius:['24%','88%'],
    nodeClick:'rootToNode', sort:null, emphasis:{focus:'ancestor'},
    labelLayout:{hideOverlap:true},
    itemStyle:{borderColor:context.grafana.theme.isDark?'#181b1f':'#ffffff', borderWidth:1.5},
    label:{rotate:'tangential', color:text, fontSize:11, overflow:'truncate',
      formatter:p => p.data.value/root.bytes<0.02 ? ' ' : p.name.length>22 ? p.name.slice(0,21)+'…' : p.name},
    levels
  }]
};
