#!/usr/bin/env node
// minitouch.js —— minitouch 客户端（协议层）
// 设备端：/data/local/tmp/minitouch 已运行；adb forward tcp:PORT localabstract:minitouch
// 协议：banner 三行（v / ^ / $），之后每条指令一行，最后发 c 提交
'use strict';
const net = require('net');

const DEFAULTS = { host: '127.0.0.1', port: 1111, timeout: 5000 };

class MiniTouch {
  constructor(opts = {}) { this.o = Object.assign({}, DEFAULTS, opts); this.sock = null; this.info = null; this._buf = ''; }

  connect() {
    return new Promise((resolve, reject) => {
      const s = net.connect(this.o.port, this.o.host);
      this.sock = s;
      let done = false;
      const timer = setTimeout(() => { if (!done) { done = true; s.destroy(); reject(new Error('banner 超时')); } }, this.o.timeout);
      s.setNoDelay(true);
      s.on('data', d => {
        this._buf += d.toString('latin1');
        if (done) return;
        const lines = this._buf.split('\n');
        if (lines.length >= 4 && this._buf.includes('$')) {
          const v = lines.find(l => l.startsWith('v '));
          const c = lines.find(l => l.startsWith('^ '));
          const pid = lines.find(l => l.startsWith('$ '));
          if (v && c && pid) {
            const [, ver] = v.split(' ');
            const [, maxContacts, maxX, maxY, maxPressure] = c.split(' ');
            this.info = { version: ver, maxContacts: +maxContacts, maxX: +maxX, maxY: +maxY, maxPressure: +maxPressure };
            done = true; clearTimeout(timer);
            resolve(this.info);
          }
        }
      });
      s.on('error', e => { if (!done) { done = true; clearTimeout(timer); reject(e); } });
    });
  }

  _send(str) { return new Promise((res, rej) => { if (!this.sock) return rej(new Error('未连接')); this.sock.write(str, err => err ? rej(err) : res()); }); }

  // 一条完整手势：多个 step 一次性提交，减少往返
  // steps: [{type:'d'|'m'|'u', id, x, y, p}, ...]，中间可夹 {type:'w', ms}
  async gesture(steps) {
    let out = '';
    for (const s of steps) {
      if (s.type === 'w') out += `w ${s.ms}\n`;
      else if (s.type === 'u') out += `u ${s.id}\n`;
      else out += `${s.type} ${s.id} ${Math.round(s.x)} ${Math.round(s.y)} ${s.p == null ? 50 : s.p}\n`;
    }
    out += 'c\n';
    await this._send(out);
  }

  async tap(x, y, holdMs = 60, id = 0) {
    await this.gesture([{ type: 'd', id, x, y }, { type: 'w', ms: holdMs }, { type: 'u', id }]);
  }

  async swipe(x1, y1, x2, y2, ms = 200, id = 0, steps = 8) {
    const st = [{ type: 'd', id, x: x1, y: y1 }];
    for (let i = 1; i <= steps; i++) {
      st.push({ type: 'm', id, x: x1 + (x2 - x1) * i / steps, y: y1 + (y2 - y1) * i / steps });
      st.push({ type: 'w', ms: Math.round(ms / steps) });
    }
    st.push({ type: 'u', id });
    await this.gesture(st);
  }

  close() { try { this.sock && this.sock.destroy(); } catch (e) { } this.sock = null; }
}

module.exports = { MiniTouch };

if (require.main === module) {
  (async () => {
    const mt = new MiniTouch({ port: +(process.argv[2] || 1111) });
    const info = await mt.connect();
    console.log('banner:', JSON.stringify(info));
    if (process.argv[3] === 'tap') {
      const x = +process.argv[4], y = +process.argv[5];
      await mt.tap(x, y);
      console.log(`tap ${x},${y} sent`);
    }
    mt.close();
  })().catch(e => { console.log('ERROR: ' + e.message); process.exit(1); });
}
