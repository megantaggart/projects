// Synthetic interaction-logic tests; no browser, network, personal data or storage.
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../healthdb/web/app.js'),'utf8');

function app(records){
  const nodes=new Map();
  const element=()=>({value:'',addEventListener(){},replaceChildren(){},classList:{add(){},remove(){},toggle(){}},dataset:{}});
  const document={body:{classList:{add(){}}},getElementById(id){if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);},querySelector:element,querySelectorAll:()=>[]};
  class FixedDate extends Date{constructor(...args){super(...(args.length?args:['2026-12-01T12:00:00Z']));}}
  const context=vm.createContext({document,Intl,Date:FixedDate,setInterval(){},fixture:{records,groups:[]}});
  vm.runInContext(source,context);vm.runInContext('data=fixture; selected="1";',context);
  nodes.get('period').value='all';nodes.get('comparison').value='timeline';
  return {nodes,run:code=>vm.runInContext(code,context),ids:()=>Array.from(vm.runInContext('filteredRecords().map(r=>r.id)',context))};
}
const rows=[{id:1,group:'1',date:'2024-06-10',display_metric:'Synthetic weight',display_value:'70'},
            {id:2,group:'1',date:'2025-07-10',display_metric:'Synthetic weight',display_value:'71'},
            {id:3,group:'1',date:'2026-11-10',display_metric:'Synthetic weight',display_value:'72'},
            {id:4,group:'1',date:null,display_metric:'Synthetic weight',display_value:'73'}];

test('Summary is the default and all-time preserves every reading',()=>{
  const ui=app(rows);assert.equal(ui.run('page'),'summary');assert.deepEqual(ui.ids(),[3,2,1,4]);
});
test('Selecting a year filters on measurement dates',()=>{
  const ui=app(rows);ui.nodes.get('period').value='y:2025';assert.deepEqual(ui.ids(),[2]);
});
test('Recent-month filters exclude undated and older readings',()=>{
  const ui=app(rows);ui.nodes.get('period').value='3m';assert.deepEqual(ui.ids(),[3]);
});
test('A custom date range keeps its requested historical period',()=>{
  const ui=app(rows);ui.nodes.get('from').value='2024-01-01';ui.nodes.get('to').value='2025-12-31';assert.deepEqual(ui.ids(),[2,1]);
});
test('Month comparison defaults to six recorded months',()=>{
  const ui=app(Array.from({length:10},(_,i)=>({id:i+1,group:'1',date:`2026-${String(i+1).padStart(2,'0')}-10`,display_metric:'Synthetic weight',display_value:'70'})));
  ui.nodes.get('comparison').value='months';assert.deepEqual(ui.ids(),[10,9,8,7,6,5]);
});
test('Year comparison keeps every selected year rather than one source',()=>{
  const ui=app(rows);ui.nodes.get('comparison').value='years';assert.deepEqual(ui.ids(),[3,2,1,4]);
});
test('The visible navigation does not contain source-review pages',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../healthdb/web/index.html'),'utf8');
  assert.ok(html.includes('nav-summary'));assert.ok(html.includes('nav-alerts'));assert.ok(html.includes('measure-tree'));
  assert.ok(!html.includes('Source review'));assert.ok(!html.includes('<th>Origin</th>'));assert.ok(!html.includes('<th>Review</th>'));
});
