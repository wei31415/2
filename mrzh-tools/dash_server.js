#!/usr/bin/env node
// dash_server.js —— 本地看板服务：读 state.json，提供一个实时刷新的网页
// 用法：node dash_server.js [端口]       默认 8899
// 浏览器打开 http://127.0.0.1:8899
'use strict';
const http = require('http');
const fs = require('fs');

const PORT = parseInt(process.argv[2] || '8899', 10);
const STATE = 'D:\\workspace2\\mrzh-pkgs\\state.json';

const HTML = `<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>明日之后 · 采集中控</title>
<style>
  html,body{margin:0;height:100%;background:#0f1216;color:#d7dde5;font:14px/1.5 "Microsoft YaHei",sans-serif;}
  #wrap{display:flex;height:100%;}
  #cv{flex:1;display:block;}
  #side{width:300px;padding:14px 16px;border-left:1px solid #1e2630;overflow:auto;}
  h1{font-size:16px;margin:0 0 10px;color:#8fb7ff;font-weight:600;}
  .row{display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px dashed #1b232c;}
  .k{color:#7c8794;}
  .v{color:#e8eef6;font-variant-numeric:tabular-nums;}
  .tag{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;}
  .walking{background:#1d3a5c;color:#9dc7ff;}
  .aiming{background:#4a3a13;color:#ffd479;}
  .harvesting{background:#173a25;color:#7fe0a3;}
  .reviving{background:#4a1a1a;color:#ff9a9a;}
  .done{background:#243040;color:#8aa0b8;}
  .idle{background:#20262e;color:#7c8794;}
  #legend{margin-top:12px;font-size:12px;color:#8792a0;line-height:1.9;}
  .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:middle;}
</style></head>
<body><div id="wrap"><canvas id="cv"></canvas>
<div id="side">
  <h1>采集中控</h1>
  <div class="row"><span class="k">地图</span><span class="v" id="map">-</span></div>
  <div class="row"><span class="k">状态</span><span class="v"><span id="st" class="tag idle">-</span></span></div>
  <div class="row"><span class="k">轮次</span><span class="v" id="round">-</span></div>
  <div class="row"><span class="k">已采 / 跳过</span><span class="v" id="cnt">-</span></div>
  <div class="row"><span class="k">当前位置</span><span class="v" id="pos">-</span></div>
  <div class="row"><span class="k">朝向 yaw</span><span class="v" id="yaw">-</span></div>
  <div class="row"><span class="k">目标点</span><span class="v" id="tgt">-</span></div>
  <div class="row"><span class="k">距目标</span><span class="v" id="dist">-</span></div>
  <div id="legend">
    <div><span class="dot" style="background:#2f7fdd"></span>待采点位</div>
    <div><span class="dot" style="background:#49c07a"></span>已采过</div>
    <div><span class="dot" style="background:#e2543f"></span>当前目标</div>
    <div><span class="dot" style="background:#ffd166"></span>你的位置（箭头=朝向）</div>
    <div style="margin-top:8px;color:#5f6b7a">数据源：mrzh-pkgs\\state.json　每 0.5 s 刷新</div>
  </div>
</div></div>
<script>
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
let S = null, lastTs = 0;

function resize(){
  const r = cv.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  cv.width = r.width * dpr; cv.height = r.height * dpr;
  cv.style.width = r.width + 'px'; cv.style.height = r.height + 'px';
  ctx.setTransform(dpr,0,0,dpr,0,0);
}
window.addEventListener('resize', ()=>{ resize(); draw(); });
resize();

// 引擎坐标 1 单位 = 0.1 m：画图统一换成米，侧栏也按米显示
function meters(src){
  const c = JSON.parse(JSON.stringify(src));
  if(c.player) c.player = [c.player[0]/10, c.player[1]/10];
  if(c.target) c.target = [c.target[0]/10, c.target[1]/10];
  if(c.trail)  c.trail  = c.trail.map(q=>[q[0]/10, q[1]/10]);
  if(c.points) c.points = c.points.map(q=>({id:q.id, state:q.state, x:q.x/10, z:q.z/10}));
  return c;
}

function bounds(D0){
  const xs=[], zs=[];
  for(const p of (D0.points||[])){ xs.push(p.x); zs.push(p.z); }
  if(D0.player){ xs.push(D0.player[0]); zs.push(D0.player[1]); }
  if(!xs.length) return null;
  let x0=Math.min(...xs), x1=Math.max(...xs), z0=Math.min(...zs), z1=Math.max(...zs);
  const px=Math.max((x1-x0)*0.12, 40), pz=Math.max((z1-z0)*0.12, 40);
  return {x0:x0-px, x1:x1+px, z0:z0-pz, z1:z1+pz};
}

function draw(){
  const W = cv.clientWidth, H = cv.clientHeight;
  ctx.clearRect(0,0,W,H);
  ctx.fillStyle = '#0f1216'; ctx.fillRect(0,0,W,H);
  if(!S || !S.points || !S.points.length){
    ctx.fillStyle='#5f6b7a'; ctx.font='16px "Microsoft YaHei"';
    ctx.fillText('等待 state.json …（先启动采集脚本）', 30, 40);
    return;
  }
  const D = meters(S);
  const b = bounds(D);
  const m = 40;
  const sx = (x)=> m + (x-b.x0)/(b.x1-b.x0)*(W-m*2);
  const sy = (z)=> H-m - (z-b.z0)/(b.z1-b.z0)*(H-m*2);

  // 网格
  const spanX=b.x1-b.x0, spanZ=b.z1-b.z0;
  let step=50; for(const s of [5,10,20,25,50,100,200,250,500]){ if(Math.max(spanX,spanZ)/s<=8){ step=s; break; } }
  ctx.strokeStyle='#161d25'; ctx.lineWidth=1; ctx.font='11px Consolas'; ctx.fillStyle='#3d4753';
  for(let x=Math.ceil(b.x0/step)*step; x<=b.x1; x+=step){ const X=sx(x); ctx.beginPath(); ctx.moveTo(X,m); ctx.lineTo(X,H-m); ctx.stroke(); ctx.fillText(x, X+2, H-m+14); }
  for(let z=Math.ceil(b.z0/step)*step; z<=b.z1; z+=step){ const Y=sy(z); ctx.beginPath(); ctx.moveTo(m,Y); ctx.lineTo(W-m,Y); ctx.stroke(); ctx.fillText(z, 4, Y-3); }
  ctx.strokeStyle='#2a3442'; ctx.strokeRect(m,m,W-m*2,H-m*2);

  // 轨迹
  if(D.trail && D.trail.length>1){
    ctx.strokeStyle='rgba(255,209,102,0.35)'; ctx.lineWidth=2; ctx.beginPath();
    D.trail.forEach((p,i)=>{ const X=sx(p[0]), Y=sy(p[1]); i?ctx.lineTo(X,Y):ctx.moveTo(X,Y); });
    ctx.stroke();
  }

  // 目标连线
  if(D.target && D.player){
    ctx.strokeStyle='rgba(226,84,63,0.55)'; ctx.setLineDash([6,5]); ctx.lineWidth=1.5;
    ctx.beginPath(); ctx.moveTo(sx(D.player[0]), sy(D.player[1])); ctx.lineTo(sx(D.target[0]), sy(D.target[1])); ctx.stroke();
    ctx.setLineDash([]);
  }

  // 点位
  for(const p of (D.points||[])){
    const X=sx(p.x), Y=sy(p.z);
    let fill='#2f7fdd', r=6;
    if(p.state==='done'){ fill='#49c07a'; r=5; }
    if(p.state==='going'){ fill='#e2543f'; r=8; }
    ctx.beginPath(); ctx.arc(X,Y,r,0,Math.PI*2); ctx.fillStyle=fill; ctx.fill();
    if(p.state==='going'){ ctx.strokeStyle='rgba(226,84,63,0.45)'; ctx.lineWidth=2; ctx.beginPath(); ctx.arc(X,Y,r+6,0,Math.PI*2); ctx.stroke(); }
    ctx.fillStyle='#93a2b4'; ctx.font='12px Consolas'; ctx.fillText(p.id, X+9, Y-7);
  }

  // 玩家
  if(D.player){
    const X=sx(D.player[0]), Y=sy(D.player[1]);
    const yaw=(S.yaw||0)*Math.PI/180;
    const dx=Math.sin(yaw), dz=Math.cos(yaw);
    ctx.save(); ctx.translate(X,Y);
    ctx.rotate(Math.atan2(-dz, dx));      // 屏幕 y 向下，z 向上
    ctx.beginPath(); ctx.moveTo(13,0); ctx.lineTo(-8,8); ctx.lineTo(-4,0); ctx.lineTo(-8,-8); ctx.closePath();
    ctx.fillStyle='#ffd166'; ctx.fill();
    ctx.restore();
    ctx.beginPath(); ctx.arc(X,Y,3.5,0,Math.PI*2); ctx.fillStyle='#fff3c4'; ctx.fill();
  }
}

function fmt(v){ return (v===null||v===undefined)?'-':v; }
function render(){
  const $ = id=>document.getElementById(id);
  if(!S){ return; }
  $('map').textContent = S.map || '-';
  const stEl=$('st'); stEl.textContent = ({idle:'待机',walking:'前往中',aiming:'瞄准中',harvesting:'采集中',reviving:'复活中',done:'已结束'})[S.status]||S.status;
  stEl.className = 'tag ' + (S.status||'idle');
  $('round').textContent = S.round || '-';
  $('cnt').textContent = (S.done||0) + ' / ' + (S.skip||0);
  $('pos').textContent = S.player ? (S.player[0]/10).toFixed(1)+'m, '+(S.player[1]/10).toFixed(1)+'m' : '-';
  $('yaw').textContent = (S.yaw!==undefined&&S.yaw!==null) ? S.yaw.toFixed(1)+'°' : '-';
  $('tgt').textContent = S.target ? ('#'+S.targetIdx+'  '+(S.target[0]/10).toFixed(1)+', '+(S.target[1]/10).toFixed(1)) : '-';
  $('dist').textContent = (S.target&&S.player) ? (Math.hypot(S.target[0]-S.player[0], S.target[1]-S.player[1])/10).toFixed(1)+' m' : '-';
  const age = S.ts ? ((Date.now()-S.ts)/1000) : null;
  document.title = (S.map||'') + (age!==null&&age>5 ? '（数据已 '+Math.round(age)+'s 未更新）' : '');
}

async function tick(){
  try{
    const r = await fetch('state?t='+Date.now());
    S = await r.json();
    render(); draw();
  }catch(e){}
  setTimeout(tick, 500);
}
tick();
</script></body></html>`;

const server = http.createServer((req, res) => {
  if (req.url.startsWith('/state')) {
    let body = '{}';
    try { body = fs.readFileSync(STATE, 'utf8'); } catch (e) { body = '{"points":[]}'; }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(body);
    return;
  }
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(HTML);
});

server.listen(PORT, '127.0.0.1', () => {
  console.log('看板已启动： http://127.0.0.1:' + PORT);
  console.log('数据源： ' + STATE);
  console.log('（关闭本窗口即停止；采集脚本照常运行，不受影响）');
});
