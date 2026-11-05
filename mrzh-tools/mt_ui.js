#!/usr/bin/env node
// mt_ui.js —— 把 mt_ui_map.json 里的基准坐标换算成"当前分辨率下的 screen 坐标 + minitouch raw 坐标"
'use strict';
const fs = require('fs');
const { execFileSync } = require('child_process');
const { MiniTouch } = require('./minitouch.js');

const ADB = 'D:\\Program Files\\Netease\\MuMu\\nx_main\\adb.exe';
const DEV = 'emulator-5554';
const MAP_PATH = 'D:\\workspace2\\mrzh-pkgs\\mt_ui_map.json';

const MAP = JSON.parse(fs.readFileSync(MAP_PATH, 'utf8').replace(/^\uFEFF/, ''));
const BASE = MAP._meta['基准分辨率'];

function screenSize() {
  const raw = execFileSync(ADB, ['-s', DEV, 'shell', 'wm size'], { encoding: 'latin1' }).toString();
  const m = /(\d+)x(\d+)/.exec(raw);
  return { W: Math.max(+m[1], +m[2]), H: Math.min(+m[1], +m[2]) };
}

class TouchUI {
  constructor() { this.mt = null; this.info = null; this.W = 0; this.H = 0; }

  async init() {
    await require('./mt_boot.js').ensureMinitouch({ quiet: true });   // 自愈：进程/转发丢了自动补
    const sz = screenSize();
    this.W = sz.W; this.H = sz.H;
    this.mt = new MiniTouch({ port: 1111 });
    this.info = await this.mt.connect();
    return this;
  }

  // 基准坐标 -> 当前屏幕坐标
  toScreen(p) {
    return { x: Math.round(p.x * this.W / BASE.W), y: Math.round(p.y * this.H / BASE.H) };
  }
  // 当前屏幕坐标 -> minitouch raw
  toRaw(sx, sy) {
    const rx = Math.round(this.info.maxX * (1 - sy / this.H));
    const ry = Math.round(this.info.maxY * (sx / this.W));
    return {
      x: Math.max(0, Math.min(this.info.maxX - 1, rx)),
      y: Math.max(0, Math.min(this.info.maxY - 1, ry)),
    };
  }
  async tapScreen(sx, sy, holdMs = 150) {
    const r = this.toRaw(sx, sy);
    // ★ 用触点 2：0 号是摇杆、1 号是视角拖拽，UI 点击绝不能借它们，否则会把走路打断
    await this.mt._send(`d 2 ${r.x} ${r.y} 50\nc\n`);
    await new Promise(x => setTimeout(x, holdMs));
    await this.mt._send('u 2\nc\n');
  }
  async tapNamed(name, holdMs = 150) {
    const p = MAP.button[name];
    if (!p) throw new Error('没有这个点位: ' + name);
    const s = this.toScreen(p);
    await this.tapScreen(s.x, s.y, holdMs);
    return s;
  }
  // 横滑（改 yaw） / 竖滑（改 pitch）
  async swipeScreen(x0, y0, x1, y1, ms = 350, steps = 10) {
    const a = this.toRaw(x0, y0), b = this.toRaw(x1, y1);
    await this.mt._send(`d 1 ${a.x} ${a.y} 50\nc\n`);
    await new Promise(x => setTimeout(x, 50));
    for (let i = 1; i <= steps; i++) {
      const xx = Math.round(a.x + (b.x - a.x) * i / steps);
      const yy = Math.round(a.y + (b.y - a.y) * i / steps);
      await this.mt._send(`m 1 ${xx} ${yy} 50\nc\n`);
      await new Promise(x => setTimeout(x, Math.max(20, Math.round(ms / steps))));
    }
    await this.mt._send('u 1\nc\n');
  }
  // 浮动摇杆推杆：anchor 为基准坐标里的起点，dx/dy 是屏幕像素偏移
  async pushStick(dx, dy, holdMs = 1200) {
    const a = this.toScreen(MAP.gesture.joystick_anchor);
    const b = { x: a.x + dx, y: a.y + dy };
    const ra = this.toRaw(a.x, a.y), rb = this.toRaw(b.x, b.y);
    await this.mt._send(`d 0 ${ra.x} ${ra.y} 50\nc\n`);
    await new Promise(x => setTimeout(x, 60));
    for (let i = 1; i <= 6; i++) {
      const xx = Math.round(ra.x + (rb.x - ra.x) * i / 6);
      const yy = Math.round(ra.y + (rb.y - ra.y) * i / 6);
      await this.mt._send(`m 0 ${xx} ${yy} 50\nc\n`);
      await new Promise(x => setTimeout(x, 30));
    }
    await new Promise(x => setTimeout(x, holdMs));
    await this.mt._send('u 0\nc\n');
  }
  // 回血一轮：开箱 -> 点 1 号格 -> 读条 6s
  async healOnce() {
    const t = MAP.timing;
    await this.tapNamed('medical_box');
    await new Promise(x => setTimeout(x, t.box_open_wait_ms));
    await this.tapNamed('slot1_medkit', t.slot_tap_hold_ms);
    await new Promise(x => setTimeout(x, t.heal_cast_ms));
  }
  close() { try { this.mt.close(); } catch (e) { } }
}

module.exports = { TouchUI, MAP };

if (require.main === module) {
  (async () => {
    const ui = await new TouchUI().init();
    console.log(`分辨率 ${ui.W}x${ui.H}  触摸板 ${ui.info.maxX}x${ui.info.maxY}`);
    const rows = Object.entries(MAP.button).map(([k, v]) => {
      const s = ui.toScreen(v), r = ui.toRaw(s.x, s.y);
      return `${v.verified ? '✓' : '·'} ${k.padEnd(15)} 基准(${v.x},${v.y})  屏幕(${s.x},${s.y})  raw(${r.x},${r.y})`;
    });
    console.log(rows.join('\n'));
    ui.close();
  })().catch(e => { console.log('ERROR ' + e.message); process.exit(1); });
}
