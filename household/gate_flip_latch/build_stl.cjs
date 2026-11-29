// Dependency-free mesh export for the default SCAD dimensions.
const fs = require('node:fs');
const path = require('node:path');
const L=150, W=33, D=60, T=4, PX=12, PZ=-12, R=2.25, ROOF=26;
const ring = Array.from({length:17},(_,i)=>-R+2*R*i/16);
const xs=[0,PX-6,...ring.map(v=>PX+v),PX+6,ROOF,L];
const zs=[-D,PZ-6,...ring.map(v=>PZ+v),PZ+6,0,T];
const ys=[-T,0,W,W+T];
function filled(i,j,k){
  if(i<0||j<0||k<0||i>=xs.length-1||j>=3||k>=zs.length-1)return false;
  const x=(xs[i]+xs[i+1])/2,z=(zs[k]+zs[k+1])/2;
  const roof=x>=ROOF&&z>0;
  const cheek=j!==1&&z<0;
  const hole=Math.abs(x-PX)<R&&Math.abs(z-PZ)<R;
  return roof||(cheek&&!hole);
}
function vertex(i,j,k){
  let x=xs[i],z=zs[k],dx=x-PX,dz=z-PZ;
  const m=Math.max(Math.abs(dx),Math.abs(dz));
  // Warp the square hole boundary into a circle, fading to the outer grid.
  if(m>0&&m<6){
    const blend=m<=R?1:(6-m)/(6-R);
    const factor=1+blend*(m/Math.hypot(dx,dz)-1);
    x=PX+dx*factor; z=PZ+dz*factor;
  }
  return [x,W+T-ys[j],T-z].map(v=>Math.round(v*1e7)/1e7);
}
const triangles=[];
function face(v){triangles.push([v[0],v[1],v[2]],[v[0],v[2],v[3]]);}
for(let i=0;i<xs.length-1;i++)for(let j=0;j<3;j++)for(let k=0;k<zs.length-1;k++){
  if(!filled(i,j,k))continue;
  const p=(a,b,c)=>vertex(i+a,j+b,k+c);
  if(!filled(i-1,j,k))face([p(0,0,0),p(0,0,1),p(0,1,1),p(0,1,0)]);
  if(!filled(i+1,j,k))face([p(1,0,0),p(1,1,0),p(1,1,1),p(1,0,1)]);
  if(!filled(i,j-1,k))face([p(0,0,0),p(1,0,0),p(1,0,1),p(0,0,1)]);
  if(!filled(i,j+1,k))face([p(0,1,0),p(0,1,1),p(1,1,1),p(1,1,0)]);
  if(!filled(i,j,k-1))face([p(0,0,0),p(0,1,0),p(1,1,0),p(1,0,0)]);
  if(!filled(i,j,k+1))face([p(0,0,1),p(1,0,1),p(1,1,1),p(0,1,1)]);
}
const sub=(a,b)=>a.map((v,i)=>v-b[i]);
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0);
const edges=new Map();let volume=0;
const body=triangles.map(([a,b,c])=>{
  const n=cross(sub(b,a),sub(c,a)),mag=Math.hypot(...n);
  if(mag<1e-10)throw Error('Degenerate face');
  volume+=dot(a,cross(b,c))/6;
  for(const [u,v]of[[a,b],[b,c],[c,a]]){
    const us=u.join(','),vs=v.join(','),key=[us,vs].sort().join('|');
    const e=edges.get(key)||{count:0,winding:0};e.count++;e.winding+=us<vs?1:-1;edges.set(key,e);
  }
  return `facet normal ${n.map(v=>v/mag).join(' ')}\n outer loop\n${[a,b,c].map(v=>'  vertex '+v.join(' ')).join('\n')}\n endloop\nendfacet`;
}).join('\n');
if([...edges.values()].some(e=>e.count!==2||e.winding!==0))throw Error('Non-manifold or inconsistent mesh');
if(volume<=0)throw Error('Incorrect volume');
fs.writeFileSync(path.join(__dirname,'gate_flip_latch.stl'),'solid gate_flip_latch\n'+body+'\nendsolid gate_flip_latch\n');
console.log(JSON.stringify({triangles:triangles.length,watertight:true,consistentWinding:true,volume_mm3:Math.round(volume),bounds_mm:[L,W+2*T,D+T],inside_width_mm:W,hole_mm:2*R},null,2));
