const $ = id => document.getElementById(id);
const canvas = $('panel');
const context = canvas.getContext('2d');
// Deliberately illustrative: actual panel clock fonts/styles vary by controller.
const glyphs = {
  '0':['11111','10001','10011','10101','11001','10001','11111'],
  '1':['00100','01100','00100','00100','00100','00100','01110'],
  '2':['11110','00001','00001','11110','10000','10000','11111'],
  '3':['11110','00001','00001','01110','00001','00001','11110'],
  '4':['10010','10010','10010','11111','00010','00010','00010'],
  '5':['11111','10000','10000','11110','00001','00001','11110'],
  '6':['01111','10000','10000','11110','10001','10001','01110'],
  '7':['11111','00001','00010','00100','01000','01000','01000'],
  '8':['01110','10001','10001','01110','10001','10001','01110'],
  '9':['01110','10001','10001','01111','00001','00001','11110'],
  ':':['0','1','1','0','1','1','0'], '-':['00000','00000','00000','11111','00000','00000','00000'],
};
let latestState;
let previousEvents = '';
let busy = false;
let lastError = '';

function renderPanel(text, brightness) {
  const pixels = Array.from({length:16}, () => Array(96).fill(false));
  const widths = [...text].map(char => glyphs[char][0].length);
  let x = Math.floor((96 - (widths.reduce((a,b)=>a+b,0) + text.length - 1) * 2) / 2);
  for (const char of text) {
    const glyph = glyphs[char];
    glyph.forEach((row,y) => [...row].forEach((bit,dx) => {
      if (bit !== '1') return;
      for(let sy=0;sy<2;sy++) for(let sx=0;sx<2;sx++) {
        const px=x+dx*2+sx, py=1+y*2+sy;
        if(px>=0 && px<96) pixels[py][px]=true;
      }
    }));
    x += (glyph[0].length + 1) * 2;
  }
  context.fillStyle='#080b0a';context.fillRect(0,0,canvas.width,canvas.height);
  const level=Math.max(0.035,brightness/100);
  for(let y=0;y<16;y++) for(let x=0;x<96;x++) {
    context.beginPath();context.arc(x*12+6,y*12+6,3.5,0,Math.PI*2);
    context.fillStyle=pixels[y][x]?`rgba(241,192,112,${level})`:'#182019';context.fill();
  }
  canvas.setAttribute('aria-label',`Simulated kitchen clock ${text}, brightness ${brightness} percent`);
}
const age = value => value === null ? 'No sample yet' : value < 1000 ? 'Just now' :
  value < 60_000 ? `${Math.floor(value/1000)}s ago` : `${Math.floor(value/60_000)}m ago`;

async function control(body) {
  try {
    const response=await fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const result=await response.json();if(!response.ok) throw new Error(result.error);
    lastError='';await refresh();
  } catch(error) { lastError=error.message;$('notice').textContent=lastError;$('notice').className='notice error'; }
}

function render(state) {
  latestState=state;
  const demo=state.source.mode==='demo';
  $('mode').textContent=demo?'PC time · demo':'Chrony · NTP mode';
  $('source').textContent=demo?'PC time / rehearsal':state.ntpHost;
  const sample=state.source.sample;
  $('health').textContent=demo?'Demo only':state.source.state+(sample?` · stratum ${sample.stratum}`:'');
  $('local').textContent=state.local?`${state.local.date} ${state.local.text}`:'Waiting for NTP';
  $('zone').textContent=state.timeZone;
  $('sample-age').textContent=demo?'Demo only':age(state.source.ageMs);
  $('clock-age').textContent=age(state.clockSetAgeMs);
  $('link').textContent=state.connected?'Connected (simulated)':'Disconnected (simulated)';
  $('connection').textContent=state.connected?'Disconnect simulated panel':'Reconnect simulated panel';
  $('scenario').disabled=!demo;
  $('brightness').textContent=`${state.brightness.applied}%`;
  $('brightness-meter').value=state.brightness.applied;
  $('lux-value').textContent=state.sensor.valid?Math.round(state.sensor.lux):'—';
  $('dimming-status').textContent=!state.sensor.valid?`Sensor unavailable${state.sensor.stale?' / stale':''} · holding brightness`:
    `Smoothed target ${state.brightness.desired}% · brightness writes are rate limited`;
  let notice=demo?'Demonstration uses PC time. The panel, Bluetooth connection and ambient sensor are simulated.':
    state.source.state==='waiting'?`Waiting for ${state.ntpHost}. The clock stays unset until a valid NTP response arrives.`:
    state.source.state==='holdover'?'NTP is unavailable or stale. Time continues from the last accepted sample.':
    `Time accepted from ${state.ntpHost}, stratum ${sample.stratum}. Panel and light sensor are simulated.`;
  if(state.source.error) notice+=` ${state.source.error}`;
  if(!state.connected) notice+=' The simulated panel keeps its own clock until reconnection.';
  $('notice').textContent=lastError||notice;
  $('notice').className=`notice${lastError||(!demo&&state.source.state!=='synchronised')?' error':''}`;
  renderPanel(state.panel.text,state.brightness.applied);
  const eventKey=state.events.map(event=>event.id).join(',');
  if(eventKey!==previousEvents) {
    previousEvents=eventKey;
    $('events').replaceChildren(...state.events.map(event=>{
      const li=document.createElement('li'), kind=document.createElement('span'), body=document.createElement('div');
      const code=document.createElement('code'), detail=document.createElement('span');
      kind.className='kind';kind.textContent=event.kind==='clock'?'CLOCK':'BRIGHTNESS';
      code.textContent=event.hex;detail.className='detail';detail.textContent=event.detail;
      body.append(code,detail);li.append(kind,body);return li;
    }));
  }
}
async function refresh() {
  if(busy)return;busy=true;
  try {const response=await fetch('/api/state');if(!response.ok)throw new Error(`HTTP ${response.status}`);render(await response.json());}
  catch(error){$('notice').textContent=`Emulator connection lost: ${error.message}. Check the Node process.`;$('notice').className='notice error';}
  finally{busy=false;}
}
let luxTimer;
$('lux').addEventListener('input',()=>{
  $('sensor-fault').checked=false;$('lux-value').textContent=$('lux').value;
  clearTimeout(luxTimer);luxTimer=setTimeout(()=>control({lux:Number($('lux').value)}),80);
});
document.querySelectorAll('[data-lux]').forEach(button=>button.addEventListener('click',()=>{
  clearTimeout(luxTimer);$('sensor-fault').checked=false;$('lux').value=button.dataset.lux;void control({lux:Number(button.dataset.lux)});
}));
$('sensor-fault').addEventListener('change',()=>{clearTimeout(luxTimer);void control({lux:$('sensor-fault').checked?null:Number($('lux').value)});});
$('connection').addEventListener('click',()=>latestState&&control({connected:!latestState.connected}));
$('scenario').addEventListener('change',()=>control({scenario:$('scenario').value}));
await refresh();setInterval(refresh,250);
