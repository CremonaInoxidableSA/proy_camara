'use strict';
const $=id=>document.getElementById(id), eco=kit.kind==='eco', ovp=kit.kind==='ovp';
const langs=['ES','EN','PT'], names=Object.keys(kit.profiles);
let lang=0, dark=false, page=0, own=false, raw=false, model=kit.default, running=true, fault=false, hot=false, alarm='', acked=false, channel=0;
let triggers=0;
let samples=[], log=[], vals={}, tick=0, level=68, threshold=140, imageData, boxes=[], loaded=false;
const t=k=>(words[k]||kit.text[k])[lang];
const esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const measurement=(k,v)=>v==null?'—':Number(v).toFixed(['pressure','vib'].includes(k)?2:['count','rpm'].includes(k)?0:1);
const units={temp:'°C',pressure:'bar',level:'%',vib:'mm/s',rpm:'rpm',flow:'L/min',count:''};
const series=ovp?['count']:eco?['temp','pressure','vib','level','rpm']:['temp','pressure','level','flow'];
const keys=ovp?['camera','trend','events','diag']:[eco?'process':'ports','trend','events','diag'];
const fmt=d=>d.toTimeString().slice(0,8);
function remember(){
 try{localStorage.setItem('ifm-'+kit.kind,JSON.stringify([lang,dark]))}catch{}
}
try{const saved=JSON.parse(localStorage.getItem('ifm-'+kit.kind));if(saved&&langs[saved[0]])[lang,dark]=saved}catch{}
function theme(){
 document.documentElement.classList.toggle('dark',dark);
 document.querySelectorAll('.theme').forEach(b=>{b.textContent=dark?'☀':'☾';b.title=t('theme');b.setAttribute('aria-label',t('theme'))});
 remember();
}
function translate(){
 document.documentElement.lang=langs[lang].toLowerCase();$('lang').value=langs[lang];
 document.querySelectorAll('[data-t]').forEach(e=>e.textContent=t(e.dataset.t));
 $('guide').href='08_DOCUMENTATION/'+langs[lang]+'.html';$('prompt').textContent=kit.name+' · '+t('prompt');
 theme();if(!$('sim').hidden)layout();
}
$('lang').onchange=e=>{lang=langs.indexOf(e.target.value);translate()};
document.querySelectorAll('.theme').forEach(b=>b.onclick=()=>{dark=!dark;theme()});
$('copy').onclick=async()=>{try{await navigator.clipboard.writeText($('prompt').textContent);$('copy').textContent=t('copied')}catch{const range=document.createRange();range.selectNodeContents($('prompt'));getSelection().removeAllRanges();getSelection().addRange(range)}};
for(const m of names){
 const p=kit.profiles[m];$('models').add(new Option(m+(eco?' · '+p.inches+'″ · '+p.width+'×'+p.height:''),m));
}
$('models').onchange=e=>{model=e.target.value;layout()};
$('case').onclick=()=>{$('shell').classList.toggle('bare');fit()};
$('scale').onclick=()=>{raw=!raw;fit()};
function fit(){
 if($('sim').hidden)return;
 const sh=$('shell'),w=sh.offsetWidth,h=sh.offsetHeight;
 const factor=raw?1:Math.min(1,(innerWidth-22)/w,Math.max(300,innerHeight-235)/h);
 sh.style.transform='scale('+factor+')';$('holder').style.width=w*factor+'px';$('holder').style.height=h*factor+'px';
 $('scale').textContent=raw?'↔':'1:1';
}
window.addEventListener('resize',fit);
function button(parent,name,fn,cls=''){
 const b=document.createElement('button');b.textContent=name;b.onclick=fn;b.className=cls;parent.append(b);return b;
}
function start(project){
 own=project;page=0;model=own?kit.project.model:kit.default;
 $('home').hidden=true;$('sim').hidden=false;
 $('shell').classList.toggle('bare',!eco);$('case').hidden=!eco;raw=false;
 if(!own&&!samples.length)sample();layout();
}
$('demo').onclick=()=>start(false);$('new').onclick=()=>start(true);
$('back').onclick=()=>{$('sim').hidden=true;$('home').hidden=false};
function go(i){if(!own){page=i;layout()}}
document.addEventListener('keydown',e=>{
 if($('sim').hidden||own||e.ctrlKey||e.altKey||e.metaKey)return;
 if(/^F[1-4]$/.test(e.key)){e.preventDefault();go(+e.key[1]-1)}
});
function layout(){
 const p=kit.profiles[model],lcd=$('lcd');$('models').value=model;
 lcd.style.width=p.width+'px';lcd.style.height=p.height+'px';lcd.classList.toggle('big',p.height>600);
 $('mode').textContent=own?t('new'):t('demo');
 $('title').textContent=own?(kit.project.name||t('new')):t('demoTitle');
 $('note').textContent=t(eco?'note':'deviceNote')+(p.ethernet===0?' · '+t('noeth'):'');
 const nav=document.querySelector('nav');nav.replaceChildren();$('left').replaceChildren();$('right').replaceChildren();
 keys.forEach((k,i)=>{
  const b=button($(i<2?'left':'right'),'F'+(i+1),()=>go(i),!own&&page===i?'lit':'');b.disabled=own;
  if(!own)button(nav,t(k),()=>go(i),page===i?'active':'');
 });
 if(own)button(nav,t('back'),()=>$('back').click());
 controls();draw();fit();
}
function controls(){
 const a=$('actions');a.replaceChildren();if(own)return;
 if(eco)button(a,t(running?'stop':'run'),()=>{running=!running;refresh()});
 if(ovp){
  button(a,t('load'),()=>file.click());button(a,t('reset'),()=>{loaded=false;makeSample();refresh()});
  const label=document.createElement('label');label.textContent=t('threshold')+' '+threshold;
  const slide=document.createElement('input');slide.type='range';slide.min=10;slide.max=250;slide.value=threshold;
  slide.oninput=()=>{threshold=+slide.value;label.firstChild.nodeValue=t('threshold')+' '+threshold;detect();sample();draw()};
  label.append(slide);a.append(label);button(a,t('trigger'),()=>{if(!fault){triggers++;detect();sample();go(0)}}).disabled=fault;
 }else button(a,t(hot?'normal':'hot'),()=>{hot=!hot;refresh()});
 button(a,t(fault?'restore':'fault'),()=>{fault=!fault;refresh()});
 button(a,t('download'),download);
}
function refresh(){sample();controls();draw()}
function sample(){
 tick++;const s=Math.sin(tick/9);level=Math.max(0,Math.min(100,level+(running ? .23 : -.45)));
 if(ovp&&!imageData)makeSample();
 vals=ovp?{count:fault?null:boxes.length}:{temp:fault?null:hot?87+s:54+4*s,pressure:running?5+.6*s:0,vib:running?2+.18*Math.cos(tick/5):0,level,rpm:running?Math.round(1440+20*s):0,flow:20+3*s};
 const next=fault?'offline':hot?'high':'';
 if(alarm!==next){
  if(alarm)record(alarm,'clear');
  alarm=next;acked=false;if(alarm)record(alarm,'');
 }
 samples.push({utc:new Date().toISOString(),...vals});if(samples.length>3600)samples.shift();
}
function record(code,state){log.unshift([fmt(new Date()),code,state]);log.length=Math.min(100,log.length)}
function download(){
 const rows=['UTC,mode,'+series.join(','),...samples.map(s=>[s.utc,'SIM',...series.map(k=>s[k]==null?'':+s[k].toFixed(3))].join(','))];
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([rows.join('\r\n')],{type:'text/csv'}));a.download=kit.kind+'-SIM.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
}
function metric(k,max){
 const v=vals[k],pct=Math.max(0,Math.min(100,v/max*100));
 return '<div class="card metric"><div class="label">'+t(k)+'</div><div class="value '+(v==null||k==='temp'&&hot?'bad':'')+'">'+measurement(k,v)+' <span class="unit">'+units[k]+'</span></div><div class="track"><div style="width:'+pct+'%"></div></div><small>'+(v==null?t('offline'):k==='rpm'?t('motor')+' · '+t(running?'on':'off'):'0 – '+max+' '+units[k])+'</small></div>';
}
function process(){
 const h=level*1.56;
 return '<div class="process"><div class="card tank"><b class="label">'+t('level')+' · T-01</b><svg viewBox="0 0 220 205"><defs><clipPath id="tank"><rect x="33" y="16" width="120" height="156" rx="22"/></clipPath></defs><path d="M93 172V188H184V110H203" fill="none" stroke="var(--sub)" stroke-width="6"/><rect x="33" y="16" width="120" height="156" rx="22" fill="var(--paper)" stroke="var(--sub)" stroke-width="4"/><g clip-path="url(#tank)"><rect x="33" y="'+(172-h)+'" height="'+h+'" width="120" fill="var(--blue)" opacity=".83"/><path d="M33 55h28M33 94h36M33 133h28" stroke="var(--card)" stroke-width="3"/></g><circle cx="184" cy="160" r="19" fill="var(--card)" stroke="var(--sub)" stroke-width="3"/><path d="M172 168l12 -22 12 22Z" fill="var(--'+(running?'good':'sub')+')"/></svg><div class="value">'+level.toFixed(1)+'<span class="unit"> %</span></div><b class="'+(running?'good':'muted')+'">'+t('pump')+' · '+t(running?'on':'off')+'</b></div>'+metric('temp',100)+metric('pressure',10)+metric('vib',8)+metric('rpm',2000)+'</div>';
}
function ports(){
 const n=kit.profiles[model].ports;
 return '<div class="ports">'+Array.from({length:n},(_,i)=>{
  const k=series[i],v=vals[k];return '<div class="card"><b class="'+(!k?'muted':v==null?'bad':'good')+'">● P'+(i+1)+'</b><div>'+(k?t(k):t('idle'))+'<small>'+(k?t(v==null?'offline':'sensor'):'')+'</small></div><strong>'+(k?measurement(k,v)+' '+units[k]:'—')+'</strong></div>';
 }).join('')+'</div>';
}
function graph(){
 const k=series[channel],data=samples.slice(-60).map(s=>s[k]),max=Math.max(1,...data.filter(v=>v!=null))*1.15;
 let path='',pen=false;
 data.forEach((v,i)=>{if(v==null){pen=false;return}path+=(pen?'L':'M')+(54+i*10.7)+' '+(220-200*v/max);pen=true});
 return '<div class="graph card"><div class="row"><select id="series">'+series.map((key,i)=>'<option '+(channel===i?'selected':'')+'>'+t(key)+'</option>').join('')+'</select><b>'+measurement(k,vals[k])+' '+units[k]+'</b><small>'+t('last')+'</small></div><svg viewBox="0 0 700 240">'+[0,.25,.5,.75,1].map(x=>'<path d="M54 '+(220-200*x)+'H695" stroke="var(--stroke)"/><text x="0" y="'+(225-200*x)+'" font-size="14" fill="var(--sub)">'+(max*x).toFixed(1)+'</text>').join('')+'<path d="'+path+'" stroke="var(--orange)" fill="none" stroke-width="3"/></svg></div>';
}
const row=(a,b)=>'<div class="row"><span>'+a+'</span><b>'+b+'</b></div>';
function draw(){
 const panel=$('content'),p=kit.profiles[model];
 $('flag').textContent=t('sim')+(!own&&alarm?' • '+t(alarm):'');$('flag').className=!own&&alarm?'bad':'';
 document.querySelector('time').textContent=fmt(new Date());
 if(own){
  const vars=kit.project.variables;
  panel.innerHTML=vars.length?'<div class="card">'+vars.map(v=>row(esc(v.name),esc(v.value)+' '+esc(v.unit))).join('')+'</div>':'<div class="card center"><h2>'+t('blank')+'</h2><p>'+t('edit')+'</p></div>';return;
 }
 if(page===0){
  if(ovp)vision(panel);else panel.innerHTML=eco?process():ports();
 }else if(page===1){
  if(document.activeElement===$('series')&&$('series'))return;
  panel.innerHTML=graph();$('series').onchange=e=>{channel=e.target.selectedIndex;e.target.blur();draw()};
 }else if(page===2){
  const html='<div class="card"><div class="row"><b class="'+(alarm?'bad':'good')+'">'+t(alarm||'ok')+'</b>'+(alarm?acked?t('acked'):'<button id="ack">'+t('ack')+'</button>':'')+'</div>'+log.map(([time,code,state])=>row(time+' · '+t(code),state?t(state):'●')).join('')+'</div>';
  if(panel.dataset.last!==html||!panel.querySelector('.row'))panel.innerHTML=html;
  panel.dataset.last=html;
  if($('ack'))$('ack').onclick=()=>{acked=true;record(alarm,'acked');draw()};
 }else panel.innerHTML='<div class="card">'+row(kit.name,'v'+kit.version)+row(t('source'),model+' · '+t('sim'))+row(t('sample'),samples.length+' / 3600')+row(ovp?'IO-Link':'P1',t(fault?'offline':'ready'))+(eco?row('LCD',p.width+' × '+p.height+' · '+p.inches+'″')+row('Ethernet / CAN / USB / Video',[p.ethernet,p.can,p.usb,p.video].join(' / ')):ovp?row(t('threshold'),threshold):row('IO-Link',p.ports+' '+t('ports')))+row('UTC',samples.at(-1).utc)+'</div>';
 if(page!==2)panel.dataset.last='';
}
const file=document.createElement('input');file.type='file';file.accept='image/jpeg,image/png';
const surface=document.createElement('canvas');surface.width=320;surface.height=200;
const ctx=surface.getContext('2d',{willReadFrequently:true});
file.onchange=async()=>{
 const f=file.files[0];if(!f)return;
 try{
  if(!['image/jpeg','image/png'].includes(f.type)||f.size>8388608)throw Error();
  const im=await createImageBitmap(f);const ratio=Math.min(320/im.width,200/im.height);
  ctx.fillStyle='#000';ctx.fillRect(0,0,320,200);ctx.drawImage(im,(320-im.width*ratio)/2,(200-im.height*ratio)/2,im.width*ratio,im.height*ratio);im.close();
  imageData=ctx.getImageData(0,0,320,200);loaded=true;detect();refresh();go(0);
 }catch{alert(t('badFile'))}finally{file.value=''}
};
function makeSample(){
 ctx.fillStyle='#182331';ctx.fillRect(0,0,320,200);
 for(let i=0;i<6;i++){
  const x=60+i%3*100,y=i<3?51:147;
  ctx.beginPath();ctx.arc(x,y,26,0,Math.PI*2);ctx.arc(x,y,10,0,Math.PI*2,true);
  ctx.fillStyle=i===2?'#b1b5ba':'#e7ecf1';ctx.fill();
 }
 imageData=ctx.getImageData(0,0,320,200);detect();
}
function detect(){
 const mask=new Uint8Array(64000),data=imageData.data;
 for(let i=0;i<mask.length;i++)mask[i]=(data[4*i]+data[4*i+1]+data[4*i+2])/3>=threshold;
 boxes=[];
 for(let i=0;i<mask.length;i++){
  if(!mask[i])continue;
  let x0=320,x1=0,y0=200,y1=0,n=0;const stack=[i];mask[i]=0;
  while(stack.length){
   const j=stack.pop(),x=j%320,y=Math.floor(j/320);n++;
   x0=Math.min(x,x0);x1=Math.max(x,x1);y0=Math.min(y,y0);y1=Math.max(y,y1);
   for(const a of [x?j-1:-1,x<319?j+1:-1,j-320,j+320])if(mask[a]){mask[a]=0;stack.push(a)}
  }
  if(n>=55)boxes.push([x0,y0,x1-x0+1,y1-y0+1]);
 }
}
function vision(panel){
 panel.innerHTML='<div class="vision"><canvas width="320" height="200"></canvas><div class="card"><b>'+t('count')+'</b><div class="value">'+(fault?'—':boxes.length)+'</div><b class="'+(fault?'bad':'good')+'">IO-Link · '+t(fault?'offline':'ready')+'</b><small>'+t('vision')+'</small><small>'+t('threshold')+' · '+threshold+'</small><small>'+t('trigger')+' · '+triggers+'</small></div></div>';
 const c=panel.querySelector('canvas').getContext('2d');c.putImageData(imageData,0,0);
 if(!fault)boxes.forEach(([x,y,w,h],i)=>{c.strokeStyle='#ff8200';c.lineWidth=1.5;c.strokeRect(x-2,y-2,w+4,h+4);c.fillStyle='#ffae50';c.fillText(i+1,x,y-5)});
}
translate();setInterval(()=>{if(!$('sim').hidden){if(!own){sample();draw()}else document.querySelector('time').textContent=fmt(new Date())}},1000);
