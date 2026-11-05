#!/usr/bin/env node
// mt_boot.js —— minitouch 自愈：设备在线 → adb root → 进程在跑 → 端口转发在 → 能连上
// 任何一步缺了就补，反复几次仍不行才报错。
'use strict';
const { execFileSync } = require('child_process');
const net = require('net');

const ADB = 'D:\\Program Files\\Netease\\MuMu\\nx_main\\adb.exe';
const CANDIDATES = ['emulator-5554', '127.0.0.1:7555'];
const PORT = 1111;
const BIN = '/data/local/tmp/minitouch';

const run = (args, opts = {}) => execFileSync(ADB, args, { encoding: 'latin1', timeout: 30000, ...opts }).toString();
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

function pickDevice() {
  const out = run(['devices']);
  const alive = out.split(/\r?\n/)
    .map(l => l.trim())
    .filter(l => /\sdevice$/.test(l))
    .map(l => l.split(/\s+/)[0]);
  for (const c of CANDIDATES) if (alive.includes(c)) return c;
  return alive[0] || null;
}

function isRoot(dev) {
  try { return /\buid=0\(/.test(run(['-s', dev, 'shell', 'id'])); } catch (e) { return false; }
}

function touchRunning(dev) {
  try { return /minitouch/.test(run(['-s', dev, 'shell', 'ps -A | grep -i minitouch'])); } catch (e) { return false; }
}

function hasForward(dev) {
  try { return new RegExp(`${dev}\\s+tcp:${PORT}\\s+localabstract:minitouch`).test(run(['-s', dev, 'forward', '--list'])); } catch (e) { return false; }
}

function canConnect() {
  return new Promise(resolve => {
    const s = net.connect(PORT, '127.0.0.1');
    const t = setTimeout(() => { s.destroy(); resolve(false); }, 1200);
    s.on('data', () => { clearTimeout(t); s.destroy(); resolve(true); });
    s.on('error', () => { clearTimeout(t); resolve(false); });
  });
}

async function ensureMinitouch({ quiet = false } = {}) {
  const say = m => { if (!quiet) console.log('  [minitouch] ' + m); };

  let dev = pickDevice();
  if (!dev) throw new Error('没有在线设备（adb devices 为空）');
  say('设备 ' + dev);

  if (!isRoot(dev)) {
    say('没有 root → adb root');
    try { run(['-s', dev, 'root']); } catch (e) { }
    for (let i = 0; i < 10 && !isRoot(dev); i++) sleep(1000);
    if (!isRoot(dev)) throw new Error('adb root 失败');
  }

  for (let attempt = 1; attempt <= 3; attempt++) {
    if (!touchRunning(dev)) {
      say('minitouch 没在跑 → 启动');
      try {
        run(['-s', dev, 'shell', `nohup ${BIN} -d /dev/input/event4 >/dev/null 2>&1 &`]);
      } catch (e) { }
      sleep(1500);
    }
    if (!hasForward(dev)) {
      say('端口转发丢了 → 重建 tcp:' + PORT);
      try { run(['-s', dev, 'forward', `tcp:${PORT}`, 'localabstract:minitouch']); } catch (e) { }
      sleep(500);
    }
    if (await canConnect()) { say('就绪'); return dev; }
    say(`第 ${attempt} 次仍连不上 → 重启 minitouch`);
    try { run(['-s', dev, 'shell', 'killall minitouch']); } catch (e) { }
    sleep(800);
  }
  throw new Error('minitouch 自愈失败（重启模拟器或检查 /data/local/tmp/minitouch）');
}

module.exports = { ensureMinitouch, ADB };

if (require.main === module) {
  ensureMinitouch().then(d => console.log('OK ' + d)).catch(e => { console.log('FAIL ' + e.message); process.exit(1); });
}
