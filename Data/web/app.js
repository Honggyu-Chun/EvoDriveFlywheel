'use strict';

const state = {token: '', page: 'overview', revision: 0, collections: [], active: '', collection: null, anchor: 0, view: 'normal_view'};
const target = document.querySelector('#content');
const titles = {overview:'Overview', collections:'Collections', distribution:'Distribution', review:'Quality review', scenes:'Scene explorer', versions:'Dataset versions'};
const cameras = [['pcam_l0','Front left'], ['pcam_f0','Front'], ['pcam_r0','Front right'], ['pcam_l1','Rear left'], ['pcam_b0','Rear'], ['pcam_r1','Rear right']];
const imageKinds = [['camera','RGB'],['camera_depth','Depth'],['camera_semantic','Semantic'],['camera_instance','Instance']];
const rgbColors = ['#05756b','#3e69c2','#d28d27','#a350a1','#b94760','#5c718a'];
const int = new Intl.NumberFormat('en');
let replay = null;

function element(tag, text = '', className = '') {
  const item = document.createElement(tag);
  if (text !== '') item.textContent = text;
  if (className) item.className = className;
  return item;
}
function card(title, parent = target) {
  const node = element('section', '', 'card');
  if (title) node.append(element('h2', title));
  parent.append(node);
  return node;
}
function button(name, action, cls = '') {
  const node = element('button', name, cls);
  node.type = 'button';
  node.onclick = () => Promise.resolve(action()).catch(error => notice(error.message, true));
  return node;
}
function select(options, active, label, action) {
  const node = element('select');
  node.setAttribute('aria-label', label);
  for (const [id, title] of options) {
    const opt = element('option', title);
    opt.value = id;
    node.append(opt);
  }
  node.value = active;
  if (action) node.onchange = () => Promise.resolve(action(node.value)).catch(error => notice(error.message, true));
  return node;
}
function notice(message, error = false) {
  const line = document.querySelector('#status');
  line.textContent = message;
  line.className = error ? 'error' : '';
  line.hidden = !message;
}
async function api(path, body, asBlob = false) {
  const headers = {Authorization: `Bearer ${state.token}`};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {headers, method: body === undefined ? 'GET' : 'POST', body: body === undefined ? undefined : JSON.stringify(body)});
  if (!response.ok) {
    const json = await response.json().catch(() => ({}));
    throw new Error(json.error || (response.status === 401 ? 'Access token rejected.' : `Request failed (${response.status}).`));
  }
  return asBlob ? response.blob() : response.json();
}
function statusPill(value) { return element('span', value, `pill ${value.toLowerCase().split(' ')[0]}`); }
function table(parent, titles, rows) {
  const node = element('table');
  const head = node.createTHead().insertRow();
  titles.forEach(title => head.append(element('th', title)));
  const body = node.createTBody();
  rows.forEach(row => {
    const tr = body.insertRow();
    row.forEach(value => {
      const td = tr.insertCell();
      td.append(value instanceof Node ? value : String(value ?? '—'));
    });
  });
  parent.append(node);
}
function showJson(parent, data) { parent.append(element('pre', JSON.stringify(data, null, 2))); }
function groupBy(rows, pick) {
  const counts = new Map();
  for (const row of rows) for (const label of [].concat(pick(row) || 'Unknown')) counts.set(label, (counts.get(label) || 0) + 1);
  return Array.from(counts, ([label, count]) => [label, count]).sort((a,b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}
async function refresh() {
  const data = await api('/api/collections');
  state.collections = data.collections;
  state.revision = data.revision;
  state.purpose = data.purpose;
  document.querySelector('#revision').textContent = `Review revision ${int.format(state.revision)}`;
  if (!state.active && state.collections.length) state.active = state.collections[0].collection_id;
}
async function loadCollection(id) {
  state.active = id;
  state.collection = await api(`/api/collection/${id}`);
  const rows = state.collection.report.scenes;
  if (!rows.some(row => row.anchor_us === state.anchor && row.view === state.view)) {
    const first = rows.find(row => row.status === 'PASS') || rows[0];
    if (first) { state.anchor = first.anchor_us; state.view = first.view; }
  }
}
function setPage(page) {
  state.page = page;
  clearInterval(replay);
  replay = null;
  for (const item of document.querySelectorAll('nav button')) {
    if (item.dataset.page === page) item.setAttribute('aria-current','page');
    else item.removeAttribute('aria-current');
  }
  document.querySelector('#page-title').textContent = titles[page];
  target.replaceChildren();
  target.hidden = !state.token;
  return renderers[page]();
}
async function openCollection(id, page, scene = null) {
  if (scene) { state.anchor = scene.anchor_us; state.view = scene.view; }
  await loadCollection(id);
  await setPage(page);
}
function collectionPicker(parent) {
  parent.append(select(state.collections.map(col => [col.collection_id, `${col.spec.town} · ${col.spec.route_id} · ${col.episode_status}`]), state.active, 'Episode', id => openCollection(id, state.page)));
}
function overview() {
  const cols = state.collections;
  const total = key => cols.reduce((sum, col) => sum + (col[key] || 0), 0);
  const viewTotal = cols.reduce((sum, col) => sum + Object.values(col.counts).reduce((a,b) => a+b,0), 0);
  const wall = cols.reduce((s, col) => s + (col.episode_checks.find(rule => rule.rule_id === 'expert.official')?.observed.wall_seconds || 0), 0);
  const valid = cols.reduce((s, col) => s + (col.counts.PASS || 0), 0);
  const metrics = element('div', '', 'metrics');
  target.append(metrics);
  for (const [label, number] of [['Collections', int.format(cols.length)], ['Camera anchors', int.format(total('anchors'))], ['Recorded views', int.format(viewTotal)], ['Valid TFv6 views', int.format(valid)], ['Research approved', int.format(total('eligible'))], ['Raw storage', `${(total('source_bytes') / 2**20).toFixed(1)} MiB`]]) {
    const panel = card('', metrics);
    panel.classList.add('metric');
    panel.append(element('span', label), element('strong', number));
  }
  const panels = element('div', '', 'cols'); target.append(panels);
  const checks = card('Episode quality', panels);
  table(checks, ['Status','Episodes'], groupBy(cols, col => col.episode_status).map(([key,val]) => [statusPill(key),val]));
  const performance = card('Acquisition', panels);
  table(performance, ['Metric','Value'], [['Total simulation', `${cols.reduce((sum,col) => sum+(col.episode_checks.find(rule=>rule.rule_id==='expert.official')?.observed.simulation_seconds||0),0).toFixed(1)} s`], ['Official wall time', `${wall.toFixed(1)} s`], ['Valid views per wall hour', wall ? Math.round(3600*valid/wall) : '—']]);
  collectionList(card('Collected episodes'));
}
function collectionList(parent, filter = '') {
  const cols = state.collections.filter(col => `${col.spec.town} ${col.spec.route_path} ${col.episode_status} ${col.collection_id}`.toLowerCase().includes(filter.toLowerCase()));
  table(parent, ['Route', 'Town', 'Seed', 'Episode quality', 'Anchors', 'Research views'], cols.map(col => [
    button(col.spec.route_path.split('/').slice(-2).join(' / '), () => openCollection(col.collection_id, 'review'), 'link'),
    col.spec.town, col.spec.traffic_manager_seed, statusPill(col.episode_status), col.anchors, col.eligible]));
}
function collections() {
  const panel = card('Collection browser'); panel.classList.add('scroll');
  const input = element('input'); input.type = 'search'; input.placeholder = 'Search town, scenario, route or status'; input.setAttribute('aria-label','Search collections');
  const results = element('div');
  panel.append(input, results);
  collectionList(results);
  input.oninput = () => { results.replaceChildren(); collectionList(results, input.value); };
}
function chart(parent, series, mode = 'xy', markers = []) {
  const node = element('canvas'); node.width = 680; node.height = 320; parent.append(node);
  const c = node.getContext('2d');
  c.fillStyle = '#f8fbfd'; c.fillRect(0,0,680,320);
  const lines = series.filter(points => Array.isArray(points.points) && points.points.length);
  if (!lines.length) { c.fillStyle = '#53667a'; c.fillText('No measured values for this selection', 28, 55); return; }
  const points = lines.flatMap(line => line.points).concat(markers);
  const xmin = Math.min(0,...points.map(p=>p[0])), xmax = Math.max(1,...points.map(p=>p[0]));
  const ymin = Math.min(-.7,...points.map(p=>p[1])), ymax = Math.max(.7,...points.map(p=>p[1]));
  const xscale = mode === 'meters' ? Math.min(600/(xmax-xmin), 240/(ymax-ymin)) : 600/(xmax-xmin);
  const yscale = mode === 'meters' ? xscale : 240/(ymax-ymin);
  const x = value => 50+(value-xmin)*xscale, y = value => 270-(value-ymin)*yscale;
  c.font = '12px system-ui';
  c.strokeStyle = '#cbd7e4'; c.beginPath(); c.moveTo(50,y(0)); c.lineTo(650,y(0)); c.stroke();
  for (let j=0;j<5;j++) {
    const tx=xmin+(xmax-xmin)*j/4;
    c.fillStyle='#53667a'; c.fillText(tx.toFixed(1),x(tx)-8,289);
  }
  lines.forEach((line,i) => {
    c.beginPath(); c.strokeStyle = line.color || rgbColors[i%rgbColors.length]; c.lineWidth=2.5;
    line.points.forEach(([a,b], j) => j===0 ? c.moveTo(x(a),y(b)) : c.lineTo(x(a),y(b)));
    c.stroke();
  });
  c.fillStyle = '#b94760';
  markers.forEach(([a,b]) => { c.beginPath(); c.arc(x(a),y(b),4,0,Math.PI*2); c.fill(); });
  const names = [...new Set(lines.map(line=>line.name))].filter(Boolean);
  if (names.length) parent.append(element('p', names.join(' · '), 'muted'));
}
async function distribution() {
  const reports = await Promise.all(state.collections.map(col=>api(`/api/collection/${col.collection_id}`)));
  const rows = reports.flatMap(data=>data.report.scenes.map(row=>({...row,collection:data.report.collection_id})));
  if (state.page !== 'distribution') return;
  const controls = card('Slice collected data');
  const groupers = {
    'Lateral maneuver': row=>row.reviewed_tags.lateral || row.taxonomy.surrounding?.lateral,
    'Longitudinal maneuver': row=>row.taxonomy.surrounding?.longitudinal,
    'Scenario family': row=>row.taxonomy.scenario_family,
    'Interaction': row=>row.taxonomy.interaction?.map(entry=>entry.label).join(', ') || 'None recorded',
    'Town × lateral': row=>`${row.taxonomy.environment?.town} / ${row.taxonomy.surrounding?.lateral}`,
    'Sensor view': row=>row.view,
  };
  const picks=Object.keys(groupers).map(key=>[key,key]);
  const category = select(picks, picks[0][0], 'Group by', redraw);
  const value = select([['all','All views'],['eligible','Research approved'],['valid','Valid TFv6 views']], 'all','Selection',redraw);
  const townOptions=[...new Set(rows.map(row=>row.taxonomy.environment?.town).filter(Boolean))];
  const chosenTown=select([['','All towns'],...townOptions.map(town=>[town,town])],'','Town filter',redraw);
  const weather=select([['','All weather'],['rain','Rain'],['dry','Dry']],'','Weather filter',redraw);
  const panels=element('div');
  controls.append(category,value,chosenTown,weather); target.append(panels);
  function redraw() {
    panels.replaceChildren();
    const matching=rows.filter(row=>{
      const env=row.taxonomy.environment;
      if(chosenTown.value && env?.town!==chosenTown.value) return false;
      if(weather.value && (!env?.weather || (env.weather.precipitation>0 ? 'rain' : 'dry')!==weather.value)) return false;
      return true;
    });
    const chosen=matching.filter(row=>value.value==='all'||(value.value==='eligible' ? row.eligible : row.status==='PASS'));
    const counts=groupBy(chosen,groupers[category.value]);
    const summary=card('Distribution before and after research approval',panels);
    const allCounts=new Map(groupBy(matching,groupers[category.value]));
    const approved=new Map(groupBy(matching.filter(row=>row.eligible),groupers[category.value]));
    table(summary,['Category','Selected views','Collected views','Research approved'],counts.map(([k,n])=>[k,n,allCounts.get(k)||0,approved.get(k)||0]));
    const label=select([['','All groups'],...counts.map(([k])=>[k,k])],'','Trajectory group',()=>drawTraj());
    const traj=card('Observed two-second ego trajectories · forward / right (m)',panels); traj.append(label); const traces=element('div');traj.append(traces);
    function drawTraj() {
      traces.replaceChildren();
      const included=chosen.filter(row=>!label.value||[].concat(groupers[category.value](row) || 'Unknown').includes(label.value));
      const indexed=included.filter(row=>row.taxonomy.future?.trajectory_forward_right_m?.length);
      chart(traces,indexed.slice(0,100).map(row=>({points:row.taxonomy.future.trajectory_forward_right_m,color:'#087d75'})),'meters');
      table(traces,['Matching scene','Status'],indexed.slice(0,8).map(row=>[button(row.id.split('/').slice(-2).join(' / '),()=>openCollection(row.collection,'scenes',row),'link'),statusPill(row.status)]));
    }
    drawTraj();
    const maps = card('Recorded CARLA positions by town · XY (m)',panels);
    const towns = [...new Set(chosen.map(row=>row.taxonomy.environment?.town).filter(Boolean))];
    for (const town of towns) {
      maps.append(element('h3',town));
      const byEpisode = Map.groupBy ? Map.groupBy(chosen.filter(row=>row.taxonomy.environment?.town===town),row=>row.collection) : new Map(reports.map(re=>[re.report.collection_id,chosen.filter(row=>row.collection===re.report.collection_id&&row.taxonomy.environment?.town===town)]));
      chart(maps,[...byEpisode.values()].map(series=>({points:series.map(row=>row.taxonomy.position_carla_m.slice(0,2))})),'meters');
    }
    const physical = card('Measured physical quantities',panels);
    const units={speed_mps:'m/s',target_speed_mps:'m/s',tracking_error_m:'m',steer:'normalized',ttc_s:'s',clearance_m:'m',headway_s:'s',accel_mps2:'m/s²',jerk_mps3:'m/s³',lateral_accel_mps2:'m/s²',curvature_per_m:'1/m'};
    table(physical,['Quantity','Unit','Valid','Missing','Min','Median','Max'],Object.entries(units).map(([key,unit])=>{
      const nums=chosen.map(row=>row.taxonomy.physical?.[key]).filter(Number.isFinite).sort((a,b)=>a-b);
      return [key,unit,nums.length,chosen.length-nums.length,nums.at(0)?.toFixed(2),nums.at(Math.floor(nums.length/2))?.toFixed(2),nums.at(-1)?.toFixed(2)];
    }));
  }
  redraw();
}
async function updateReview(kind, action, targetId, reason, payload) {
  await api(`/api/collection/${state.active}/review`, {revision:state.revision,kind,action,target:targetId,reason,payload});
  notice('Review saved.');
  await refresh(); await loadCollection(state.active); await setPage(state.page);
}
async function review() {
  const tools = card('Select episode'); collectionPicker(tools);
  if (!state.active) return;
  const {report,audit}=await api(`/api/collection/${state.active}`);
  const summary=card(`${report.spec.town} · ${report.spec.route_id}`); summary.append(statusPill(report.episode_status));
  const reason=element('textarea'); reason.placeholder='Review reason or notes'; reason.setAttribute('aria-label','Review reason'); summary.append(reason);
  const actions=element('div','','controls');summary.append(actions);
  for (const [name,action] of [['Approve episode','approve'],['Approve passing views','approve_pass'],['Exclude episode','exclude'],['Clear episode decision','clear']]) {
    const b=button(name,()=>updateReview('episode',action,report.episode_id,reason.value));
    if (action.startsWith('approve') && !['PASS','REVIEW'].includes(report.episode_status)) b.disabled=true;
    actions.append(b);
  }
  actions.append(button('Run validation',async()=>{
    await api(`/api/collection/${state.active}/validate`,{});
    const id=state.active;
    notice('Quality validation is running.');
    const check=async()=>{
      const result=await api(`/api/collection/${id}/validate`);
      if(result.status==='RUNNING') setTimeout(()=>check().catch(e=>notice(e.message,true)),1000);
      else { notice(result.error || `Validation ${result.status.toLowerCase()}.`, Boolean(result.error)); await refresh(); if(state.page==='review') await setPage('review'); }
    };
    await check();
  }));
  for (const rule of report.episode_checks) {
    const panel=card(rule.rule_id); panel.append(statusPill(rule.status),element('p',rule.expected,'muted')); showJson(panel,rule.observed);
  }
  const recent=card('Review history');
  table(recent,['Revision','Action','Scope','Reason','Reviewer','Time','Restore'],audit.map(item=>[item.revision,item.action,item.kind,item.reason,item.reviewer,item.created_at,button('Restore',async()=>{
    await api(`/api/collection/${state.active}/restore`,{revision:state.revision,audit_revision:item.revision});
    await refresh(); await setPage('review'); notice(`Restored review revision ${item.revision}.`);
  },'link')]));
  recent.append(button('Open scene explorer',()=>setPage('scenes'),'primary'));
}
async function scenes() {
  const bar=card('Episode and capture time'); collectionPicker(bar);
  if (!state.active) return;
  const {report}=await api(`/api/collection/${state.active}`);
  const rows=report.scenes;
  if(!rows.length) { bar.append(element('p','No indexed camera anchors.')); return; }
  const matching=rows.find(row=>row.anchor_us===state.anchor&&row.view===state.view)||rows[0];
  state.anchor=matching.anchor_us; state.view=matching.view;
  const index=rows.indexOf(matching);
  const picks=element('div','','controls');bar.append(picks);
  picks.append(button('Previous',()=>move(-1)),button('Next',()=>move(1)));
  const drop=select(rows.map((row,i)=>[String(i),`${(row.anchor_us/1e6).toFixed(2)} s · ${row.view} · ${row.status}`]),String(index),'Scene anchor',i=>choose(Number(i)));
  picks.append(drop,statusPill(matching.status));
  const imageKind=select(imageKinds, 'camera', 'Camera modality', kind=>images(kind)); picks.append(imageKind);
  function move(change) { return choose((index+change+rows.length)%rows.length); }
  function choose(i) { state.anchor=rows[i].anchor_us;state.view=rows[i].view;return setPage('scenes'); }
  const scenePath=`/api/scene/${state.active}/${matching.anchor_us}/${matching.view}`;
  const grid=element('div','','cols');target.append(grid);
  const captures=card('Recorded surround cameras',grid); const gallery=element('div','','gallery');captures.append(gallery);
  function image(parent,path,label) {
    const figure=element('figure'); const node=element('img'); node.alt=label;
    figure.append(node,element('figcaption',label)); parent.append(figure);
    api(path,undefined,true).then(blob=>{
      if (!node.isConnected) return;
      const url=URL.createObjectURL(blob);node.onload=()=>URL.revokeObjectURL(url);node.src=url;
    }).catch(()=>{figure.replaceChildren(element('p',`${label} unavailable`,'muted'));});
  }
  function images(kind) { gallery.replaceChildren(); for(const [cam,label] of cameras) image(gallery,`${scenePath}/image/${kind}/${cam}`,label); }
  images('camera');
  const paths=card('Ego trajectory and official labels',grid);
  api(scenePath).then(data=>{
    if(!paths.isConnected)return;
    const future=matching.taxonomy.future?.trajectory_forward_right_m;
    const clamp=points=>points?.filter(([x,y])=>x>=-5&&x<=28&&Math.abs(y)<15);
    const boxes = data.native.object_boxes.filter(box=>clamp(box.corners_ego_xy_m).length===4);
    const outlines=boxes.map(box=>({name:'Object GT',color:'#6d829b',points:[...box.corners_ego_xy_m,box.corners_ego_xy_m[0]]}));
    chart(paths,[{name:'Actual future',points:future},{name:'Expert spatial',points:data.spatial_route},{name:'Temporal labels',points:data.temporal_waypoints},{name:'Original route',points:clamp(data.expert_original)},{name:'Modified route',points:clamp(data.expert_modified)},...outlines],'meters',clamp(data.navigation));
    showJson(paths,data.native);
  }).catch(error=>paths.append(element('p',error.message)));
  if(matching.status==='PASS') {
    const labels=card('TFv6 model data');
    for(const [kind,title] of [['stitch','Official RGB stitch'],['semantic','Perspective semantic target'],['depth','Perspective depth codes'],['bev','BEV semantic and detection centers']])image(labels,`${scenePath}/labels/${kind}`,title);
  }
  const timeline=card('Scenario timeline');
  const events=report.episode_checks.find(rule=>rule.rule_id==='scenario.observed')?.observed.events||[];
  table(timeline,['Time (s)','Event','Actor IDs','Scene'],events.map(event=>[(event.time_us/1e6).toFixed(2),event.state,event.actor_ids?.join(', '),button('Seek',()=>choose(rows.reduce((best,row,i)=>Math.abs(row.anchor_us-event.time_us)<Math.abs(rows[best].anchor_us-event.time_us)?i:best,0)),'link')]));
  let cursor=index;
  timeline.append(button('Play recorded frames',()=>{
    if(replay) return;
    replay=setInterval(()=>{
      if(!gallery.isConnected||cursor>=rows.length-1){clearInterval(replay);replay=null;return;}
      cursor++;
      const row=rows[cursor];
      gallery.replaceChildren();
      for(const [cam,label] of cameras)image(gallery,`/api/scene/${state.active}/${row.anchor_us}/${row.view}/image/${imageKind.value}/${cam}`,`${label} · ${(row.anchor_us/1e6).toFixed(2)} s`);
    },250);
  }),button('Pause',()=>{clearInterval(replay);replay=null;}));
  const editor=card('Scene review');editor.append(element('p',matching.exclusion || 'Approved for research selection'),statusPill(matching.status));
  const reason=element('textarea');reason.placeholder='Review reason';reason.setAttribute('aria-label','Scene review reason');editor.append(reason);
  const controls=element('div','','controls');editor.append(controls);
  for(const [title,kind,action,id] of [['Approve view','scene','approve',matching.id],['Exclude view','scene','exclude',matching.id],['Clear view decision','scene','clear',matching.id],['Exclude anchor and paired views','anchor','exclude',String(matching.anchor_us)],['Clear anchor exclusion','anchor','clear',String(matching.anchor_us)]]) {
    const node=button(title,()=>updateReview(kind,action,id,reason.value));
    if(action==='approve' && !['PASS','REVIEW'].includes(matching.status)) node.disabled=true;
    controls.append(node);
  }
  const start=element('input'), stop=element('input');
  for(const [field,label] of [[start,'Interval start (µs)'],[stop,'Interval end (µs)']]){field.type='number';field.min='0';field.value=String(matching.anchor_us);field.setAttribute('aria-label',label);controls.append(field);}
  for(const [label,action] of [['Exclude interval','exclude'],['Clear interval','clear']]) controls.append(button(label,()=>updateReview('interval',action,`${start.value}-${stop.value}`,reason.value,{start_us:Number(start.value),end_us:Number(stop.value)})));
  const tags=element('input'); tags.placeholder='Custom tags, separated by commas'; tags.setAttribute('aria-label','Custom tags');
  const lateral=element('input'); lateral.placeholder='Reviewed lateral maneuver'; lateral.setAttribute('aria-label','Reviewed lateral maneuver');
  const interactions=element('input'); interactions.placeholder='Reviewed interactions'; interactions.setAttribute('aria-label','Reviewed interactions');
  controls.append(lateral,interactions,tags,button('Save tag edits',()=>updateReview('tags','annotate',matching.id,reason.value,{lateral:lateral.value,interaction:interactions.value,custom:tags.value.split(',').map(v=>v.trim()).filter(Boolean)})));
  const evidence=card('Scene evidence');showJson(evidence,{checks:matching.checks,automatic:matching.taxonomy,reviewed:matching.reviewed_tags});
}
async function versions() {
  const data=await api('/api/versions');
  if(state.page!=='versions') return;
  const builder=card(`Build a ${state.purpose} dataset`);
  const choices=new Map();
  for(const col of state.collections) {
    const item=element('div','','controls');item.append(element('span',`${col.spec.town} · ${col.spec.route_id} · ${col.eligible} approved`));
    const split=select([['','Omit'],['train','Training'],['validation','Validation']],'','Split for '+col.spec.route_id);item.append(split);builder.append(item);choices.set(col.collection_id,split);
  }
  const picked=element('textarea');picked.placeholder='Optional exact Scene IDs, one per line';picked.setAttribute('aria-label','Exact scene identifiers');
  const reason=element('input');reason.placeholder='Publication reason';reason.setAttribute('aria-label','Publication reason');
  const action=element('div','','controls');builder.append(picked,action);
  function draft() {
    const splits=Object.fromEntries([...choices].filter(([,node])=>node.value).map(([id,node])=>[id,node.value]));
    const scenes= picked.value.trim() ? picked.value.trim().split(/\s+/) : undefined;
    return {splits,revision:state.revision,reason:reason.value,scenes};
  }
  const preview=element('div');builder.append(preview);
  const publishButton=button('Publish version',async()=>{
    const result=await api('/api/versions',draft());notice(`Published ${result.version} with ${result.included} views.`);await setPage('versions');
  },'primary');publishButton.disabled=true;
  for(const node of [...choices.values(),picked])node.addEventListener('input',()=>{publishButton.disabled=true;preview.replaceChildren();});
  action.append(reason,button('Preview selection',async()=>{
    const selection=await api('/api/versions/preview',draft());preview.replaceChildren(element('p',`${selection.included.length} included · ${selection.excluded.length} excluded`));
    const reasons=groupBy(selection.excluded,row=>row.reason);table(preview,['Exclusion reason','Views'],reasons);publishButton.disabled=false;
  }),publishButton);
  const history=card('Published versions');
  table(history,['Version','Purpose','Manifest SHA-256','Selection'],data.versions.map(row=>[
    button(row.version,async()=>{detail.replaceChildren();const manifest=await api(`/api/version/${row.purpose}/${row.version}`);showJson(detail,{summary:manifest.summary,sources:Object.keys(manifest.sources),revision:manifest.review_revision,reason:manifest.reason});},'link'),row.purpose,row.sha256,
    row.purpose==='research'&&data.current?.version!==row.version?button('Set current',async()=>{await api('/api/versions/current',{version:row.version,sha256:row.sha256});await setPage('versions');}):data.current?.version===row.version&&row.purpose==='research'?'Current':'Verification']));
  const detail=element('div');history.append(detail);
  if(data.versions.length>1) {
    const compare=card('Compare exact scene membership');
    const options=data.versions.map(row=>[`${row.purpose}/${row.version}`,`${row.version} · ${row.purpose}`]);
    const before=select(options,options[1][0],'Previous version');
    const after=select(options,options[0][0],'New version');
    const result=element('div');
    compare.append(before,after,button('Compare',async()=>{
      const [left,right]=await Promise.all([before.value,after.value].map(version=>api(`/api/version/${version}/scenes`)));
      const summarize=(first,second)=>first.filter(row=>!second.has(row.id));
      result.replaceChildren();
      table(result,['Split','Before','After','Added','Removed'],['train','validation'].map(split=>[
        split,left[split].length,right[split].length,
        summarize(right[split],new Set(left[split].map(row=>row.id))).length,
        summarize(left[split],new Set(right[split].map(row=>row.id))).length,
      ]));
    }),result);
  }
}
const renderers = {overview,collections,distribution,review,scenes,versions};
for(const item of document.querySelectorAll('nav button')) item.onclick=()=>{ if(state.token) setPage(item.dataset.page).catch(error=>notice(error.message,true)); };
document.querySelector('#login').onsubmit=async event=>{
  event.preventDefault();
  const login = event.currentTarget;
  state.token=document.querySelector('#token').value;
  try {
    await refresh();
    login.hidden=true;
    document.querySelector('#token').value='';
    document.querySelector('#connection').textContent=`Connected · ${state.purpose}`;
    notice('');await setPage('overview');
  } catch(error) { state.token=''; notice(error.message,true); }
};
