#!/usr/bin/env python
# -*- coding: utf-8 -*-
# mrzh_breadcrumbs_viz.py — 面包屑分布可视化
#   python mrzh_breadcrumbs_viz.py [json路径]
# 输出：mrzh_breadcrumbs_view.html（可交互：滚轮缩放/拖动/悬停信息） + mrzh_breadcrumbs_preview.png（静态预览）
import os, sys, json, math

BASE = os.path.dirname(os.path.abspath(__file__))
IN_DEFAULT = os.path.join(BASE, "mrzh_breadcrumbs_dense.json")
OUT_HTML = os.path.join(BASE, "mrzh_breadcrumbs_view.html")
OUT_PNG = os.path.join(BASE, "mrzh_breadcrumbs_preview.png")

HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>明日之后 · 面包屑分布</title>
<style>
html,body{margin:0;height:100%;background:#0d1218;color:#dfe8f0;font:14px "Microsoft YaHei",Segoe UI,sans-serif;overflow:hidden}
#top{position:fixed;left:0;top:0;right:0;height:46px;background:#141c26;border-bottom:1px solid #2a3646;display:flex;align-items:center;gap:14px;padding:0 14px;z-index:5;white-space:nowrap}
#top b{color:#7fd4ff}
#top label{user-select:none;cursor:pointer}
#top button{background:#22344a;color:#cfe6ff;border:1px solid #38546f;border-radius:5px;padding:3px 10px;cursor:pointer}
#top button:hover{background:#2c4560}
.legend{display:inline-flex;align-items:center;gap:4px;margin-right:4px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%}
#cv{position:fixed;left:0;top:46px}
#tip{position:fixed;display:none;background:#0a1620ee;border:1px solid #3b6a8f;border-radius:5px;padding:6px 9px;font-size:12px;line-height:1.5;pointer-events:none;z-index:9;white-space:nowrap}
#hint{position:fixed;right:10px;bottom:8px;color:#5c7388;font-size:12px}
</style></head><body>
<div id="top">
  <span id="live" style="color:#7fd4ff"></span>
  <span>点: <b id="npts">0</b></span>
  <span class="legend"><i class="dot" style="background:#39a6ff"></i>密集路径</span>
  <span class="legend"><i class="dot" style="background:#ff9f40"></i>手动路径</span>
  <span class="legend"><i class="dot" style="background:#ff4747"></i>开火点</span>
  <label><input type="checkbox" id="lines" checked> 连线</label>
  <label><input type="checkbox" id="onlydense"> 只看密集</label>
  <button id="fit">适应窗口</button>
  <span style="color:#7b8fa3" id="range"></span>
  <label id="addui" style="display:none"><input type="checkbox" id="addmode" checked> 点击添加</label>
  <label id="fireui" style="display:none"><input type="checkbox" id="firemode"> 开火点</label>
  <button id="undoBtn" style="display:none">撤销最后添加</button>
</div>
<canvas id="cv"></canvas>
<div id="tip"></div>
<div id="hint">滚轮=缩放  左键拖动=平移  双击=适应  （X→右，Z→下）</div>
<script>
let PTS = __DATA__;
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const tip = document.getElementById('tip');
let W=0,H=0,DPR=Math.max(1,window.devicePixelRatio||1);
let cx=0,cz=0,sc=1;
let linesOn=true, onlyDense=false;
let hover=null, drag=null;
let addMode=false, fireMode=false, _downX=0, _downY=0, _clickTimer=null;

function resize(){
  W=innerWidth; H=innerHeight-46;
  cv.width=Math.round(W*DPR); cv.height=Math.round(H*DPR);
  cv.style.width=W+'px'; cv.style.height=H+'px'; cv.style.top='46px';
  draw();
}
function fit(){
  let x0=1e9,x1=-1e9,z0=1e9,z1=-1e9;
  for(const p of PTS){ if(p.x<x0)x0=p.x; if(p.x>x1)x1=p.x; if(p.z<z0)z0=p.z; if(p.z>z1)z1=p.z; }
  if(x1<x0){ x0=-10;x1=10;z0=-10;z1=10; }
  const dx=Math.max(x1-x0,1), dz=Math.max(z1-z0,1);
  sc=Math.min((W-80)/dx,(H-80)/dz);
  cx=(x0+x1)/2; cz=(z0+z1)/2;
  draw();
}
function w2s(x,z){ return [(x-cx)*sc+W/2, (z-cz)*sc+H/2]; }
function s2w(sx,sy){ return [cx+(sx-W/2)/sc, cz+(sy-H/2)/sc]; }
function visible(p){ return !onlyDense || p.dense; }
function niceStep(px){
  const steps=[0.5,1,2,5,10,20,50,100,200,500,1000];
  for(const s of steps){ if(s*px>=55) return s; }
  return 1000;
}
function draw(){
  ctx.setTransform(DPR,0,0,DPR,0,0);
  ctx.fillStyle='#0d1218'; ctx.fillRect(0,0,W,H);
  // grid
  const step=niceStep(sc);
  const [wx0,wz0]=s2w(0,0),[wx1,wz1]=s2w(W,H);
  ctx.lineWidth=1; ctx.font='11px "Microsoft YaHei",sans-serif';
  for(let x=Math.floor(wx0/step)*step; x<=wx1; x+=step){
    const [sx]=w2s(x,0);
    ctx.strokeStyle=Math.abs(x)<1e-9?'#3a5670':'#1b2836';
    ctx.beginPath(); ctx.moveTo(sx,0); ctx.lineTo(sx,H); ctx.stroke();
    if(sc*step>=40){ ctx.fillStyle='#5b7387'; ctx.fillText((Math.round(x*10)/10).toString(), sx+3, H-6); }
  }
  for(let z=Math.floor(wz0/step)*step; z<=wz1; z+=step){
    const [,sy]=w2s(0,z);
    ctx.strokeStyle=Math.abs(z)<1e-9?'#3a5670':'#1b2836';
    ctx.beginPath(); ctx.moveTo(0,sy); ctx.lineTo(W,sy); ctx.stroke();
    if(sc*step>=40){ ctx.fillStyle='#5b7387'; ctx.fillText((Math.round(z*10)/10).toString(), 4, sy-3); }
  }
  // path line
  if(linesOn){
    ctx.lineWidth=1; ctx.strokeStyle='rgba(57,166,255,0.35)';
    ctx.beginPath(); let started=false;
    for(const p of PTS){
      if(!visible(p) || p.type==='fire'){ started=false; continue; }
      const [sx,sy]=w2s(p.x,p.z);
      if(!started){ ctx.moveTo(sx,sy); started=true; } else ctx.lineTo(sx,sy);
    }
    ctx.stroke();
  }
  // points
  let n=0;
  for(const p of PTS){
    if(!visible(p)) continue; n++;
    const [sx,sy]=w2s(p.x,p.z);
    if(sx<-5||sx>W+5||sy<-5||sy>H+5) continue;
    if(p.type==='fire'){
      ctx.fillStyle='#ff4747'; ctx.beginPath(); ctx.arc(sx,sy,Math.max(3.5,Math.min(7,sc*0.5)),0,6.2832); ctx.fill();
      ctx.strokeStyle='#ffd0d0'; ctx.lineWidth=1; ctx.stroke();
    } else if(p.dense){
      const r=p===hover?Math.max(3,Math.min(6,sc*0.28)):Math.max(1.3,Math.min(3,sc*0.14));
      ctx.fillStyle=p===hover?'#bfe9ff':'#39a6ff';
      ctx.beginPath(); ctx.arc(sx,sy,r,0,6.2832); ctx.fill();
    } else {
      ctx.fillStyle=p===hover?'#ffd7a8':'#ff9f40';
      ctx.beginPath(); ctx.arc(sx,sy,Math.max(3,Math.min(6,sc*0.35)),0,6.2832); ctx.fill();
    }
  }
  document.getElementById('npts').textContent = n;
  document.getElementById('range').textContent = 'X '+wx0.toFixed(0)+'..'+wx1.toFixed(0)+'m  Z '+wz0.toFixed(0)+'..'+wz1.toFixed(0)+'m  缩放 '+sc.toFixed(2)+'px/m';
}
function findHover(sx,sy){
  let best=null,bd=8;
  for(const p of PTS){
    if(!visible(p)) continue;
    const [x,y]=w2s(p.x,p.z);
    const d=Math.hypot(x-sx,y-sy);
    if(d<bd){ bd=d; best=p; }
  }
  return best;
}
cv.addEventListener('mousemove', e=>{
  const r=cv.getBoundingClientRect(); const sx=e.clientX-r.left, sy=e.clientY-r.top;
  if(drag){ const dx=e.clientX-drag.x, dy=e.clientY-drag.y; drag.x=e.clientX; drag.y=e.clientY; cx-=dx/sc; cz-=dy/sc; draw(); return; }
  const p=findHover(sx,sy);
  if(p!==hover){ hover=p; draw(); }
  if(p){
    tip.style.display='block';
    tip.style.left=Math.min(W-230,e.clientX+14)+'px'; tip.style.top=Math.min(H-90,e.clientY+14)+'px';
    tip.innerHTML='#'+p.seq+' · '+p.type+(p.dense?' (dense)':'')+'<br>X '+p.x.toFixed(2)+'  Z '+p.z.toFixed(2)+' m'+(p.y!=null?'  Y '+p.y.toFixed(1):'')+'<br>'+(p.yaw!=null?'yaw '+p.yaw+'° ':'')+(p.time||'');
  } else tip.style.display='none';
});
cv.addEventListener('mousedown', e=>{ _downX=e.clientX; _downY=e.clientY; drag={x:e.clientX,y:e.clientY}; });
window.addEventListener('mouseup', ()=>{ drag=null; });
cv.addEventListener('click', e=>{
  if(!addMode) return;
  if(e.detail>1) return;
  if(Math.hypot(e.clientX-_downX, e.clientY-_downY) > 5) return;
  const r=cv.getBoundingClientRect(); const sx=e.clientX-r.left, sy=e.clientY-r.top;
  const [wx,wz]=s2w(sx,sy);
  const type = fireMode ? 'fire' : 'path';
  if(_clickTimer) clearTimeout(_clickTimer);
  _clickTimer=setTimeout(()=>{
    _clickTimer=null;
    fetch('/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({x:wx,z:wz,type:type})})
      .then(r=>r.json()).then(d=>{
        if(d.ok && d.rec){
          PTS.push({seq:d.rec.seq, x:d.rec.x/10, z:d.rec.z/10, y:d.rec.y/10, type:d.rec.type, dense:false, yaw:null, time:d.rec.time});
          draw();
        }
      }).catch(()=>{});
  }, 250);
});
cv.addEventListener('mouseleave', ()=>{ hover=null; tip.style.display='none'; draw(); });
cv.addEventListener('wheel', e=>{
  e.preventDefault();
  const r=cv.getBoundingClientRect(); const sx=e.clientX-r.left, sy=e.clientY-r.top;
  const [wx,wz]=s2w(sx,sy);
  sc*= e.deltaY<0?1.2:1/1.2;
  cx=wx-(sx-W/2)/sc; cz=wz-(sy-H/2)/sc;
  draw();
},{passive:false});
cv.addEventListener('dblclick', e=>{
  if(_clickTimer){ clearTimeout(_clickTimer); _clickTimer=null; return; }
  fit();
});
document.getElementById('lines').addEventListener('change', e=>{ linesOn=e.target.checked; draw(); });
document.getElementById('onlydense').addEventListener('change', e=>{ onlyDense=e.target.checked; draw(); });
document.getElementById('fit').addEventListener('click', fit);
window.addEventListener('resize', resize);
resize(); fit();
__LIVE__
</script></body></html>
"""


def make_png(pts, path):
    try:
        from PIL import Image, ImageDraw
    except Exception as e:
        print("PIL 不可用，跳过 PNG:", e); return False
    w, h = 1600, 1200
    img = Image.new("RGB", (w, h), (13, 18, 24))
    dr = ImageDraw.Draw(img)
    if not pts:
        img.save(path); return True
    xs = [p["x"] for p in pts]; zs = [p["z"] for p in pts]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    dx = max(x1 - x0, 1); dz = max(z1 - z0, 1)
    sc = min((w - 120) / dx, (h - 120) / dz)
    cx, cz = (x0 + x1) / 2, (z0 + z1) / 2

    def w2s(x, z):
        return ((x - cx) * sc + w / 2, (z - cz) * sc + h / 2)

    # grid
    step = 10
    for gx in range(int(math.floor(x0 / step) * step), int(math.ceil(x1 / step) * step) + 1, step):
        sx = w2s(gx, 0)[0]
        dr.line([(sx, 0), (sx, h)], fill=(27, 40, 54), width=1)
        dr.text((sx + 3, h - 18), str(gx), fill=(91, 115, 135))
    for gz in range(int(math.floor(z0 / step) * step), int(math.ceil(z1 / step) * step) + 1, step):
        sy = w2s(0, gz)[1]
        dr.line([(0, sy), (w, sy)], fill=(27, 40, 54), width=1)
        dr.text((4, sy - 12), str(gz), fill=(91, 115, 135))
    # path polyline
    line = [(p["x"], p["z"]) for p in pts if p["type"] != "fire"]
    if len(line) > 1:
        dr.line([w2s(x, z) for x, z in line], fill=(45, 105, 150), width=1)
    # points
    for p in pts:
        sx, sy = w2s(p["x"], p["z"])
        if p["type"] == "fire":
            r = 6
            dr.ellipse([sx - r, sy - r, sx + r, sy + r], fill=(255, 71, 71), outline=(255, 220, 220))
        elif p.get("dense"):
            dr.ellipse([sx - 2, sy - 2, sx + 2, sy + 2], fill=(57, 166, 255))
        else:
            dr.ellipse([sx - 4, sy - 4, sx + 4, sy + 4], fill=(255, 159, 64))
    dr.text((14, 12), "MRZH breadcrumbs: %d points  X %.1f..%.1f m  Z %.1f..%.1f m" % (len(pts), x0, x1, z0, z1), fill=(223, 232, 240))
    img.save(path)
    return True


def normalize(data):
    raw = data.get("points", []) if isinstance(data, dict) else data
    pts = []
    for i, q in enumerate(raw or []):
        if not isinstance(q, dict) or q.get("x") is None or q.get("z") is None:
            continue
        try:
            pts.append({
                "seq": q.get("seq", i + 1),
                "x": round(q["x"] / 10.0, 2), "z": round(q["z"] / 10.0, 2),
                "y": round(q["y"] / 10.0, 1) if q.get("y") is not None else None,
                "type": q.get("type", "path"),
                "dense": bool(q.get("dense")),
                "yaw": q.get("yaw"), "time": q.get("time", ""),
            })
        except Exception:
            continue
    return pts


LIVE_JS = r"""
let _firstLive = true;
async function _poll(){
  try{
    const r = await fetch('/points', {cache:'no-store'});
    PTS = await r.json();
    const el = document.getElementById('live');
    if(el) el.textContent = '实时 · ' + new Date().toLocaleTimeString() + ' · ' + PTS.length + ' 点';
    if(_firstLive && PTS.length){ _firstLive = false; fit(); }
    else draw();
  }catch(e){
    const el = document.getElementById('live'); if(el) el.textContent = '等待数据...';
  }
  setTimeout(_poll, 1000);
}
_poll();
document.getElementById('addui').style.display='';
document.getElementById('fireui').style.display='';
document.getElementById('undoBtn').style.display='';
document.getElementById('addmode').addEventListener('change', e=>{ addMode=e.target.checked; });
document.getElementById('firemode').addEventListener('change', e=>{ fireMode=e.target.checked; });
document.getElementById('undoBtn').addEventListener('click', ()=>{ fetch('/undo',{method:'POST'}).then(r=>r.json()); });
addMode = document.getElementById('addmode').checked;
document.getElementById('hint').textContent = '滚轮=缩放  左键拖动=平移  单击=添加点  双击=适应  （X→右，Z→下）';
"""


def render_html(pts, live=False):
    js = json.dumps(pts, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out = HTML.replace("__DATA__", "[]" if live else js)
    return out.replace("__LIVE__", LIVE_JS if live else "")


def run_live(inp, port, open_browser=True):
    import http.server, threading, webbrowser, time

    LOCK = threading.Lock()

    def _load_db():
        try:
            with open(inp, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"version": 1, "points": []}

    def _save_db(db):
        tmp = inp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=1)
        os.replace(tmp, inp)

    def _add_point(xm, zm, typ):
        with LOCK:
            db = _load_db()
            pts = db.setdefault("points", [])
            y = 0.0; best = None
            for q in pts:
                if q.get("x") is None or q.get("z") is None:
                    continue
                dd = (q["x"] - xm * 10.0) ** 2 + (q["z"] - zm * 10.0) ** 2
                if best is None or dd < best:
                    best = dd; y = q.get("y", 0.0) or 0.0
            seq = 1
            for q in pts:
                sq = q.get("seq") or 0
                if sq >= seq:
                    seq = sq + 1
            rec = {"seq": seq, "type": typ, "dense": False,
                   "x": round(xm * 10.0, 2), "y": round(float(y), 2), "z": round(zm * 10.0, 2),
                   "time": time.strftime("%H:%M:%S"), "manual": True}
            pts.append(rec)
            _save_db(db)
            return rec, len(pts)

    def _undo_last():
        with LOCK:
            db = _load_db()
            pts = db.setdefault("points", [])
            for i in range(len(pts) - 1, -1, -1):
                if pts[i].get("manual"):
                    r = pts.pop(i)
                    _save_db(db)
                    return r, len(pts)
            return None, len(pts)

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", render_html([], live=True).encode("utf-8"))
            elif self.path.startswith("/points"):
                try:
                    pts = normalize(json.load(open(inp, "r", encoding="utf-8")))
                except Exception:
                    pts = []
                self._send(200, "application/json; charset=utf-8",
                           json.dumps(pts, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            else:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(min(n, 1 << 16)) if n > 0 else b"{}"
                data = json.loads((body.decode("utf-8") or "{}"))
            except Exception:
                data = {}
            if self.path == "/add":
                try:
                    xm = float(data.get("x")); zm = float(data.get("z"))
                    typ = data.get("type", "path")
                    if typ not in ("path", "fire"):
                        typ = "path"
                    rec, cnt = _add_point(xm, zm, typ)
                    print("[add] %s #%d (%.2f, %.2f)m  共 %d 点" % (typ, rec["seq"], xm, zm, cnt), flush=True)
                    self._send(200, "application/json; charset=utf-8",
                               json.dumps({"ok": True, "rec": rec, "count": cnt}, ensure_ascii=False).encode("utf-8"))
                except Exception as e:
                    self._send(400, "application/json", json.dumps({"ok": False, "err": str(e)}).encode("utf-8"))
            elif self.path == "/undo":
                r, cnt = _undo_last()
                if r:
                    print("[undo] 删除 #%d (%.2f, %.2f)m  共 %d 点" % (r.get("seq", 0), r["x"] / 10, r["z"] / 10, cnt), flush=True)
                self._send(200, "application/json; charset=utf-8",
                           json.dumps({"ok": r is not None, "removed": r, "count": cnt}, ensure_ascii=False).encode("utf-8"))
            else:
                self._send(404, "text/plain", b"not found")

        def log_message(self, *a):
            pass

    srv = None
    for p in range(port, port + 30):
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", p), H)
            port = p
            break
        except OSError:
            continue
    if srv is None:
        print("没有可用端口"); return
    url = "http://127.0.0.1:%d/" % port
    print("LIVE:", url, " 数据:", inp)
    print("实时刷新中（每秒读一次 json，Ctrl+C 结束）")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.shutdown()


def main():
    args = sys.argv[1:]
    inp = IN_DEFAULT; live = False; port = 8765; no_browser = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--live":
            live = True
        elif a == "--no-browser":
            no_browser = True
        elif a == "--port" and i + 1 < len(args):
            i += 1; port = int(args[i])
        else:
            inp = a
        i += 1
    if live:
        run_live(inp, port, open_browser=not no_browser)
        return
    data = json.load(open(inp, encoding="utf-8"))
    pts = normalize(data)
    open(OUT_HTML, "w", encoding="utf-8").write(render_html(pts, live=False))
    print("HTML:", OUT_HTML, os.path.getsize(OUT_HTML), "bytes,", len(pts), "points")
    if pts:
        print("X range: %.1f..%.1f m   Z range: %.1f..%.1f m" % (
            min(p["x"] for p in pts), max(p["x"] for p in pts),
            min(p["z"] for p in pts), max(p["z"] for p in pts)))
    if make_png(pts, OUT_PNG):
        print("PNG :", OUT_PNG, os.path.getsize(OUT_PNG), "bytes")


if __name__ == "__main__":
    main()
