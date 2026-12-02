'use strict';
const $=id=>document.getElementById(id);
const text=(id,value)=>{$(id).textContent=value;};
const el=(name,value,cls)=>{const n=document.createElement(name);if(value!==undefined)n.textContent=value;if(cls)n.className=cls;return n;};
const day=value=>value?new Intl.DateTimeFormat('en-GB',{day:'numeric',month:'short',year:'numeric'}).format(new Date(value.slice(0,10)+'T12:00:00')):'Date not recorded';
const when=value=>value?day(value)+(value.length>10?' · '+value.slice(11,16):''):'Date not recorded';
const number=value=>new Intl.NumberFormat('en-GB',{maximumSignificantDigits:8}).format(Number(value));
let data=null,authHeader=null,page='summary',selected=null,filtered=[],tablePage=0;
const recordOrder=(a,b)=>(b.date||'').localeCompare(a.date||'')||(b.input_observation_id??b.id)-(a.input_observation_id??a.id);
const label=r=>r.display_numeric_value!==null?(r.qualifier&&r.qualifier!=='='?r.qualifier:'')+(r.calculation_rule_id?new Intl.NumberFormat('en-GB',{minimumFractionDigits:1,maximumFractionDigits:1}).format(Number(r.display_numeric_value)):number(r.display_numeric_value)):r.display_value;
const result=r=>label(r)+(r.display_unit?' '+r.display_unit:'');
const latest=key=>data.records.filter(r=>r.group===key).sort(recordOrder)[0];
const groupFor=key=>data.groups.find(g=>g.key===key);
const tag=(value,cls='')=>el('span',value,'tag '+cls);
const rangeLabel=(bounds,unit)=>!bounds?'Not supplied':(bounds.low!==null&&bounds.high!==null?number(bounds.low)+' – '+number(bounds.high):bounds.low!==null?(bounds.low_inclusive===false?'> ':'≥ ')+number(bounds.low):(bounds.high_inclusive===false?'< ':'≤ ')+number(bounds.high))+(unit?' '+unit:'');

function showPage(next,key){
  page=next;if(key!==undefined)selected=key;
  $('summary-view').hidden=page!=='summary';$('alerts-view').hidden=page!=='alerts';$('measurements-view').hidden=page!=='measure';
  $('nav-summary').classList.toggle('active',page==='summary');$('nav-alerts').classList.toggle('active',page==='alerts');
  for(const button of document.querySelectorAll('[data-measure]')){
    const active=page==='measure'&&button.dataset.measure===selected;button.classList.toggle('active',active);
    if(active)button.closest('details').open=true;
  }
  if(page==='summary'){
    text('section-label','YOUR HEALTH');text('page-title','At a glance.');
    text('page-description','Your latest measurements. Choose a measure to explore its history.');
  }else if(page==='alerts'){
    text('section-label','DASHBOARD');text('page-title','Alerts');
    text('page-description','Latest readings outside their recorded ranges, with the measurement date shown.');
  }else{
    const group=groupFor(selected);if(!group){showPage('summary');return;}
    text('section-label',group.category);text('page-title',group.metric);
    text('page-description','Explore the combined history in '+(group.unit||'the recorded units')+'.');
    $('metric').value=selected;renderMeasure();
  }
}

function buildNavigation(){
  const opened=new Set([...document.querySelectorAll('.measure-branch[open]')].map(n=>n.querySelector('summary').textContent));
  const categories=new Map();
  for(const group of data.groups){if(!categories.has(group.category))categories.set(group.category,[]);categories.get(group.category).push(group);}
  $('measure-tree').replaceChildren();$('metric').replaceChildren();
  for(const [name,groups] of categories){
    const branch=el('details',undefined,'measure-branch');branch.append(el('summary',name));
    branch.open=opened.has(name);
    const options=el('optgroup');options.label=name;
    for(const group of groups){
      const title=group.metric+(group.unit?' · '+group.unit:'');
      const button=el('button',title);button.dataset.measure=group.key;
      button.addEventListener('click',()=>showPage('measure',group.key));branch.append(button);
      const option=el('option',title);option.value=group.key;options.append(option);
    }
    $('measure-tree').append(branch);$('metric').append(options);
  }
  const current=$('period').value;
  for(const option of [...$('period').options])if(option.value.startsWith('y:'))option.remove();
  const years=[...new Set(data.records.filter(r=>r.date).map(r=>r.date.slice(0,4)))].sort().reverse();
  for(const year of years){const option=el('option',year);option.value='y:'+year;$('period').append(option);}
  $('period').value=[...$('period').options].some(o=>o.value===current)?current:'all';
}

function alerts(){return data.groups.map(g=>({group:g,record:latest(g.key)})).filter(x=>x.record&&['high','low'].includes(x.record.display_status));}
function renderAlerts(container,limit=Infinity){
  container.replaceChildren();const items=alerts();
  if(!items.length){container.append(el('p','No latest readings are flagged outside a recorded range.','muted'));return;}
  for(const {group,record} of items.slice(0,limit)){
    const button=el('button',undefined,'alert-item');const title=el('div');
    title.append(el('strong',group.metric),el('small',when(record.date)));
    const reading=el('div');reading.append(el('strong',result(record)),tag(record.display_status==='high'?'High':'Low','flag'));
    const bounds=record.display_reference||group.reference_range;
    reading.append(el('small',bounds?'Recorded range: '+rangeLabel(bounds,group.unit):'Flagged in the recorded result'));
    button.append(title,reading);button.addEventListener('click',()=>showPage('measure',group.key));container.append(button);
  }
}

function renderSummary(){
  const priority=g=>{
    const name=g.metric.toLowerCase();const rules=[/^weight$/,/^bmi$/,/systolic/,/diastolic/,/pulse|heart rate/,/temperature/,/a1c|hba1c/,/glucose/];
    const index=rules.findIndex(pattern=>pattern.test(name));return (index<0?20:index)+(g.domain==='urine'?30:0);
  };
  const groups=[...data.groups].filter(g=>latest(g.key)).sort((a,b)=>priority(a)-priority(b)||(latest(b.key).date||'').localeCompare(latest(a.key).date||''));
  $('summary-cards').replaceChildren();
  for(const group of groups.slice(0,8)){
    const record=latest(group.key),card=el('button',undefined,'measure-card');
    card.append(el('span',group.metric,'card-label'),el('strong',label(record)),el('span',group.unit||'','card-unit'),el('small',when(record.date)));
    if(record.calculation)card.append(el('span','Calculated using recorded height','card-trend'));
    if(['high','low'].includes(record.display_status)){card.classList.add('outside-range');card.append(tag(record.display_status==='high'?'Above recorded range':'Below recorded range','flag'));}
    const previous=data.records.filter(r=>r.group===group.key&&r.date&&r.display_numeric_value!==null).sort(recordOrder)[1];
    if(previous&&record.display_numeric_value!==null){
      const difference=Number(record.display_numeric_value)-Number(previous.display_numeric_value);
      card.append(el('span',difference===0?'Unchanged from previous reading':(difference<0?'Down ':'Up ')+number(Math.abs(difference))+(group.unit?' '+group.unit:'')+' from previous reading','card-trend'));
    }
    card.addEventListener('click',()=>showPage('measure',group.key));$('summary-cards').append(card);
  }
  if(!groups.length)$('summary-cards').append(el('p','No measurements recorded yet.','muted'));
  text('alert-count',alerts().length||'');renderAlerts($('summary-alerts'),4);renderAlerts($('alerts-list'));
}

async function refresh(){
  if(!authHeader)return;
  try{
    const response=await fetch('/api/data',{cache:'no-store',headers:{Authorization:authHeader}});
    if(response.status===401){lock();text('login-error','Username or password was not accepted.');return;}
    if(!response.ok)throw Error('NAS unavailable');
    data=await response.json();document.body.classList.remove('locked');$('login-panel').hidden=true;$('login-password').value='';
    text('login-error','');$('error').hidden=true;text('connection','Connected');$('connection').className='connection';
    text('updated','Checked '+new Date().toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'}));
    text('snapshot-date','Last updated '+when(data.snapshot_modified));buildNavigation();renderSummary();showPage(page);renderCaptureStatus();
  }catch(error){
    data=null;filtered=[];clearReadings();
    $('error').hidden=false;text('error','The NAS is unavailable. Measurements will appear when the connection returns.');text('connection','Unavailable');$('connection').className='connection offline';
  }
}

function renderCaptureStatus(){
  const status=data.scale_capture,node=$('capture-status');node.hidden=!status;
  if(!status)return;
  const attention=status.offline||status.health==='needs_attention';node.classList.toggle('attention',attention);
  const last=status.last_success_at?' Last successful sync: '+when(status.last_success_at)+'.':'';
  node.textContent=(status.offline?'Scale reader is offline. Buffered readings await reconnection.':status.health==='needs_attention'?'Scale sync needs attention. Retrying; stored readings will be downloaded on reconnection.':status.health==='ready'?'Scale reader is listening.':'Scale reader is waiting for its first successful sync.')+last;
}

function filteredRecords(){
  const period=$('period').value,query=$('search').value.trim().toLowerCase(),from=$('from').value,to=$('to').value;
  const now=new Date(),dateString=date=>date.getFullYear()+'-'+String(date.getMonth()+1).padStart(2,'0')+'-'+String(date.getDate()).padStart(2,'0');
  let start='',end='';
  if(period==='12m'||period==='3m'){const date=new Date(now);date.setMonth(date.getMonth()-(period==='12m'?12:3));start=dateString(date);}
  if(period==='year')start=now.getFullYear()+'-01-01';
  if(period==='month')start=dateString(now).slice(0,7)+'-01';
  if(period.startsWith('y:')){start=period.slice(2)+'-01-01';end=period.slice(2)+'-12-31';}
  let rows=data.records.filter(r=>r.group===selected).filter(r=>!query||(r.display_metric+' '+r.display_value).toLowerCase().includes(query))
    .filter(r=>(!start||r.date&&r.date.slice(0,10)>=start)&&(!end||r.date&&r.date.slice(0,10)<=end)&&(!from||r.date&&r.date.slice(0,10)>=from)&&(!to||r.date&&r.date.slice(0,10)<=to));
  if($('comparison').value==='months'&&period==='all'&&!from&&!to){
    const months=[...new Set(rows.filter(r=>r.date).map(r=>r.date.slice(0,7)))].sort().slice(-6);
    rows=rows.filter(r=>r.date&&months.includes(r.date.slice(0,7)));
  }
  return rows.sort(recordOrder);
}

function renderMeasure(){
  if(!data||!selected)return;tablePage=0;filtered=filteredRecords();
  const group=groupFor(selected);text('chart-title',group.metric);text('measure-category',group.category);
  const last=filtered[0];text('selected-value',last?result(last):'No readings');text('selected-date',last?when(last.date):'In this period');
  renderTable();renderChart();
}

function renderTable(){
  const group=groupFor(selected),start=tablePage*12,rows=filtered.slice(start,start+12);$('records').replaceChildren();
  for(const record of rows){
    const row=el('tr'),reading=el('td');row.append(el('td',when(record.date)));
    reading.append(el('span',label(record),'result-value'),el('span',record.display_unit||'','unit'));
    if(['high','low'].includes(record.display_status))reading.append(tag(record.display_status==='high'?'High':'Low','flag'));
    row.append(reading,el('td',rangeLabel(record.display_reference||group.reference_range,group.unit)));
    const cell=el('td'),button=el('button','Details','detail-button');button.addEventListener('click',()=>details(record));cell.append(button);row.append(cell);$('records').append(row);
  }
  if(!rows.length){const row=el('tr'),cell=el('td','No readings in this period.');cell.colSpan=4;row.append(cell);$('records').append(row);}
  text('table-count',filtered.length?`${start+1}–${Math.min(start+12,filtered.length)} of ${filtered.length} readings`:'0 readings');
  $('previous').disabled=tablePage===0;$('next').disabled=start+12>=filtered.length;
}

function renderChart(){
  const group=groupFor(selected),mode=$('comparison').value,container=$('chart');container.replaceChildren();$('chart-legend').replaceChildren();
  const points=filtered.filter(r=>r.date&&r.qualifier==='='&&r.display_numeric_value!==null&&Number.isFinite(Number(r.display_numeric_value))&&Number.isFinite(Date.parse(r.date))).sort((a,b)=>a.date.localeCompare(b.date));
  text('chart-count',points.length+' numeric readings'+(group.unit?' · '+group.unit:''));
  const bounds=group.reference_range;
  text('chart-note',(bounds?bounds.label+': '+rangeLabel(bounds,group.unit)+'. ':'')+(mode==='months'&&$('period').value==='all'?'Latest six recorded months. ':'')+(filtered.length>points.length?'Bounded, categorical or undated readings remain in the table.':''));
  if(!points.length){container.append(el('p','No dated numeric readings to plot for this period.'));return;}
  const NS='http://www.w3.org/2000/svg',svg=document.createElementNS(NS,'svg');svg.setAttribute('viewBox','0 0 1000 280');
  const add=(name,attrs,value)=>{const node=document.createElementNS(NS,name);for(const [key,v]of Object.entries(attrs))node.setAttribute(key,v);if(value!==undefined)node.textContent=value;svg.append(node);return node;};
  let minimum=Math.min(...points.map(r=>Number(r.display_numeric_value))),maximum=Math.max(...points.map(r=>Number(r.display_numeric_value)));
  const showBounds=$('show-bounds').checked&&bounds;
  if(showBounds){if(bounds.low!==null)minimum=Math.min(minimum,Number(bounds.low));if(bounds.high!==null)maximum=Math.max(maximum,Number(bounds.high));}
  const padding=(maximum-minimum)*.15||Math.max(Math.abs(minimum)*.025,1);minimum-=padding;maximum+=padding;
  const coordinate=r=>mode==='years'?Date.UTC(2000,Number(r.date.slice(5,7))-1,Number(r.date.slice(8,10))):mode==='months'?Number(r.date.slice(8,10)):Date.parse(r.date);
  const times=points.map(coordinate),tmin=mode==='years'?Date.UTC(2000,0,1):mode==='months'?1:Math.min(...times),tmax=mode==='years'?Date.UTC(2000,11,31):mode==='months'?31:Math.max(...times);
  const x=t=>tmax===tmin?520:80+(t-tmin)/(tmax-tmin)*880,y=value=>230-(value-minimum)/(maximum-minimum)*195;
  if(showBounds){
    const low=bounds.low===null?minimum:Number(bounds.low),high=bounds.high===null?maximum:Number(bounds.high);
    add('rect',{x:80,y:y(high),width:880,height:y(low)-y(high),fill:'#e7f2eb',opacity:.8});
    for(const [title,value]of [['Low',bounds.low],['High',bounds.high]])if(value!==null){add('line',{x1:80,x2:960,y1:y(Number(value)),y2:y(Number(value)),stroke:'#b8864c','stroke-dasharray':'6 5'});add('text',{x:955,y:y(Number(value))-6,'text-anchor':'end'},title+' '+number(value));}
  }
  for(let i=0;i<5;i++){const value=minimum+(maximum-minimum)*i/4;add('line',{x1:80,x2:960,y1:y(value),y2:y(value),stroke:'#dfe8ec','stroke-dasharray':'3 5'});add('text',{x:68,y:y(value)+4,'text-anchor':'end'},number(Number(value.toPrecision(5))));}
  const series=new Map();for(const record of points){const key=mode==='years'?record.date.slice(0,4):mode==='months'?record.date.slice(0,7):group.metric;if(!series.has(key))series.set(key,[]);series.get(key).push(record);}
  const colors=['#087d83','#6b62ad','#c47437','#3d7da9','#ab5779','#6d853b','#69767c'];let index=0;
  for(const [key,rows]of series){
    const color=colors[index++%colors.length];rows.sort((a,b)=>coordinate(a)-coordinate(b));
    if(rows.length>1)add('path',{d:rows.map((r,i)=>(i?'L':'M')+x(coordinate(r)).toFixed(2)+','+y(Number(r.display_numeric_value)).toFixed(2)).join(' '),fill:'none',stroke:color,'stroke-width':2.5,'stroke-linejoin':'round'});
    for(const record of rows){
      const outside=['high','low'].includes(record.display_status),dot=add('circle',{cx:x(coordinate(record)),cy:y(Number(record.display_numeric_value)),r:outside?5:4,fill:color,stroke:outside?'#b54a3d':'white','stroke-width':outside?3:1.5,tabindex:0,'aria-label':when(record.date)+', '+result(record)});
      const title=document.createElementNS(NS,'title');title.textContent=when(record.date)+' · '+result(record);dot.append(title);dot.addEventListener('click',()=>details(record));dot.addEventListener('keydown',event=>{if(event.key==='Enter')details(record);});
    }
    if(mode!=='timeline')$('chart-legend').append(el('span',key,'legend-item legend-color-'+((index-1)%colors.length)));
  }
  const ticks=mode==='years'?[0,3,6,9,11].map(month=>[Date.UTC(2000,month,1),new Intl.DateTimeFormat('en-GB',{month:'short'}).format(new Date(2000,month,1))]):mode==='months'?[1,8,15,22,31].map(value=>[value,'Day '+value]):[0,.5,1].map(part=>{const value=tmin+(tmax-tmin)*part;return[value,new Intl.DateTimeFormat('en-GB',{day:'numeric',month:'short',year:'numeric'}).format(new Date(value))];});
  for(const [value,title]of ticks)add('text',{x:x(value),y:265,'text-anchor':'middle'},title);
  container.append(svg);
}

function details(record){
  $('detail-body').replaceChildren();const list=el('dl');
  const fields=[['Measurement',record.display_metric],['Result',result(record)],['Recorded',when(record.date)]];
  if(record.calculation)fields.push(['Calculation',record.calculation]);
  if(record.original_unit!==record.display_unit||record.original_value!==record.display_value)fields.push(['Original reading',record.original_value+' '+(record.original_unit||'')]);
  const bounds=record.display_reference||groupFor(record.group).reference_range;if(bounds)fields.push(['Recorded range',rangeLabel(bounds,record.display_unit)]);
  for(const [key,value]of fields)list.append(el('dt',key),el('dd',value));$('detail-body').append(list);$('details').showModal();
}

function clearReadings(){$('capture-status').hidden=true;for(const id of ['records','chart','summary-cards','summary-alerts','alerts-list','measure-tree','metric','detail-body','chart-legend'])$(id).replaceChildren();for(const id of ['selected-value','selected-date','chart-count','chart-note','alert-count','table-count'])text(id,'');if($('details').open)$('details').close();}
function lock(){authHeader=null;data=null;filtered=[];clearReadings();document.body.classList.add('locked');$('login-panel').hidden=false;}
$('nav-summary').addEventListener('click',()=>showPage('summary'));$('nav-alerts').addEventListener('click',()=>showPage('alerts'));$('all-alerts').addEventListener('click',()=>showPage('alerts'));
document.querySelector('.brand').addEventListener('click',event=>{event.preventDefault();showPage('summary');});
$('metric').addEventListener('change',()=>showPage('measure',$('metric').value));
for(const id of ['period','comparison','show-bounds'])$(id).addEventListener('change',renderMeasure);
for(const id of ['from','to','search'])$(id).addEventListener('input',renderMeasure);
$('clear-dates').addEventListener('click',()=>{$('from').value='';$('to').value='';$('period').value='all';renderMeasure();});
$('previous').addEventListener('click',()=>{tablePage--;renderTable();});$('next').addEventListener('click',()=>{tablePage++;renderTable();});
$('close-details').addEventListener('click',()=>$('details').close());$('refresh').addEventListener('click',refresh);$('logout').addEventListener('click',lock);
$('login-form').addEventListener('submit',event=>{event.preventDefault();authHeader='Basic '+btoa($('login-user').value+':'+$('login-password').value);refresh();});
document.body.classList.add('locked');setInterval(refresh,60000);
