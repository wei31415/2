#!/usr/bin/env node
// camloc_vt.js —— 基于 RTTI vtable 的相机定位（免走动、免位移簇）
// 原理：neox::world::Camera 的 vtable 相对偏移是编译期常量
//       运行时 vptr = so_base + 0x486D428
//       在堆里搜这个 vptr 得到 Camera 实例 -> *(cam+24) -> +0x90 就是 4×4 视图矩阵
// 产出：与 camfind6.js 完全兼容的 session.json（pid / region_idx / region_start / camera_matrix_off / player_pos / yaw / pitch）
'use strict';
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const ADB = 'D:\\Program Files\\Netease\\MuMu\\nx_main\\adb.exe';
const DEV = 'emulator-5554';
const BLOCK = 65536;
const PKGS = 'D:\\workspace2\\mrzh-pkgs';
const CACHE = path.join(PKGS, 'cam_cache.json');

const CAM_VT_OFF = 0x486D428;      // neox::world::Camera vtable 相对偏移（vivo 版，固定）
const SUB_OFF = 24;                // *(cam + 24) -> 视图参数子对象
const MAT_OFF = 0x90;              // 子对象 + 0x90 = 4×4 视图矩阵

function findPid() {
  for (const p of ['com.netease.mrzh.vivo', 'com.netease.mrzh', 'com.netease.mrzh.mi',
    'com.netease.mrzh.huawei', 'com.netease.mrzh.oppo', 'com.netease.mrzh.uc']) {
    try {
      const o = execFileSync(ADB, ['-s', DEV, 'shell', `pidof ${p}`], { encoding: 'latin1', timeout: 8000 }).trim();
      const v = parseInt(String(o).split(/\s+/)[0], 10);
      if (Number.isFinite(v) && v > 0) return v;
    } catch (e) { }
  }
  return 0;
}

const t0 = Date.now();
const pid = findPid();
if (!pid) { console.log('✗ 没找到游戏进程'); process.exit(1); }

// ---- maps ----
const mapsRaw = execFileSync(ADB, ['-s', DEV, 'shell', `cat /proc/${pid}/maps`],
  { encoding: 'latin1', maxBuffer: 64 * 1024 * 1024 }).split(/\r?\n/);
let SO = 0;
const allRW = [], scudo = [];
for (const l of mapsRaw) {
  const sp = l.split(/\s+/); if (sp.length < 2) continue;
  const [s, e] = sp[0].split('-').map(x => parseInt(x, 16));
  if (!SO && /libclient\.so/.test(l)) SO = s;
  if (!/^rw/.test(sp[1])) continue;
  const size = e - s;
  allRW.push({ s, e, size });
  if (/scudo:primary/.test(l) && size >= 16e6 && size <= 48e6) scudo.push({ s, e, size });
}
if (!SO) { console.log('✗ 没找到 libclient.so'); process.exit(1); }
scudo.sort((a, b) => b.size - a.size);
console.log(`pid ${pid}  so_base=0x${SO.toString(16)}  scudo 候选 ${scudo.length} 段`);

function readRange(start, len) {
  const al = Math.floor(start / BLOCK) * BLOCK;
  const cnt = Math.ceil((start - al + len) / BLOCK);
  const out = execFileSync(ADB, ['-s', DEV, 'exec-out', `dd if=/proc/${pid}/mem bs=${BLOCK} skip=${al / BLOCK} count=${cnt}`],
    { maxBuffer: cnt * BLOCK + 8 * 1024 * 1024, encoding: 'buffer', timeout: 120000 });
  return out.subarray(start - al, start - al + len);
}

function isMat(b, o) {
  if (o < 0 || o + 64 > b.length) return null;
  const r = [0, 16, 32].map(k => [b.readFloatLE(o + k), b.readFloatLE(o + k + 4), b.readFloatLE(o + k + 8)]);
  for (const v of r) if (Math.abs(Math.hypot(v[0], v[1], v[2]) - 1) > 0.02) return null;
  const d = (a, c) => a[0] * c[0] + a[1] * c[1] + a[2] * c[2];
  if (Math.abs(d(r[0], r[1])) > 0.03 || Math.abs(d(r[0], r[2])) > 0.03 || Math.abs(d(r[1], r[2])) > 0.03) return null;
  if (Math.abs(b.readFloatLE(o + 60) - 1) > 0.001) return null;
  const p = [b.readFloatLE(o + 48), b.readFloatLE(o + 52), b.readFloatLE(o + 56)];
  if (!p.every(Number.isFinite) || Math.abs(p[1]) > 20000) return null;
  return { r, p };
}

// ---- 快路径：上次的相机地址仍有效就直接用 ----
let camAddr = 0, matrix = null, matAddr = 0;
if (fs.existsSync(CACHE)) {
  try {
    const c = JSON.parse(fs.readFileSync(CACHE, 'utf8'));
    if (c.pid === pid && c.soBase === SO && c.camAddr) {
      const q = readRange(c.camAddr, 8);
      if (Number(q.readBigUInt64LE(0)) === SO + CAM_VT_OFF) {
        const p = Number(readRange(c.camAddr + SUB_OFF, 8).readBigUInt64LE(0));
        if (p > 0x1000000000) {
          const m = isMat(readRange(p + MAT_OFF - 8, 80), 8);
          if (m) { camAddr = c.camAddr; matrix = m; matAddr = p + MAT_OFF; console.log('· 走缓存，相机地址复用'); }
        }
      }
    }
  } catch (e) { }
}

// ---- 冷路径：扫 scudo 段 ----
if (!matrix) {
  const pat = Buffer.alloc(8); pat.writeBigUInt64LE(BigInt(SO + CAM_VT_OFF), 0);
  let scanned = 0;
  outer:
  for (const r of scudo) {
    for (let off = 0; off < r.size; off += 16 * 1024 * 1024) {
      const len = Math.min(16 * 1024 * 1024, r.size - off);
      let b; try { b = readRange(r.s + off, len + 8); } catch (e) { continue outer; }
      scanned += len;
      let i = -1;
      while ((i = b.indexOf(pat, i + 1)) !== -1) {
        if (i < 0 || i >= len || (r.s + off + i) % 8 !== 0) continue;
        const cam = r.s + off + i;
        try {
          const p = Number(readRange(cam + SUB_OFF, 8).readBigUInt64LE(0));
          if (!(p > 0x1000000000)) continue;
          const m = isMat(readRange(p + MAT_OFF - 8, 80), 8);
          if (!m) continue;
          if (Math.abs(m.p[0]) < 100 || Math.abs(m.p[2]) < 100) continue;   // 局部空间/远景相机排除
          if (Math.abs(m.p[0]) > 30000) continue;
          camAddr = cam; matrix = m; matAddr = p + MAT_OFF;
          break outer;
        } catch (e) { }
      }
    }
  }
  if (!matrix) { console.log(`✗ 扫了 ${(scanned / 1048576).toFixed(0)} MB 没找到主相机`); process.exit(1); }
  console.log(`· 扫描 ${(scanned / 1048576).toFixed(0)} MB 命中`);
}

const yaw = Math.atan2(matrix.r[2][0], matrix.r[2][2]) * 180 / Math.PI;
const pitch = Math.asin(Math.max(-1, Math.min(1, matrix.r[2][1]))) * 180 / Math.PI;
// 玩家 ~= 相机 + 水平前方 × 32 单位（1 单位 = 0.1 m）
const f = matrix.r[2], hz = Math.hypot(f[0], f[2]) || 1;
const px = matrix.p[0] + (f[0] / hz) * 32;
const pz = matrix.p[2] + (f[2] / hz) * 32;

// ---- 写 regions.json（刷新为当前进程的 rw 段表）----
const regions = allRW.map((r, i) => ({ idx: i, start: String(r.s), size: r.size, hex: r.s.toString(16) }));
fs.writeFileSync(path.join(PKGS, 'regions.json'), JSON.stringify(regions, null, 1));

// ---- 找矩阵所在段 ----
const idx = allRW.findIndex(r => matAddr >= r.s && matAddr < r.e);
if (idx < 0) { console.log('✗ 矩阵地址不在任何 rw 段内'); process.exit(1); }
const reg = allRW[idx];
const aligned = reg.s - (reg.s % BLOCK);
const camera_matrix_off = matAddr - aligned;

const session = {
  pid,
  region_idx: idx,
  region_start: String(reg.s),
  region_size: String(reg.size),
  camera_matrix_off,
  player_node_mo: null,
  camera_node_id: null,
  camera_node_mo: null,
  player_node_id: null,
  player_pos: [px, matrix.p[1], pz],
  yaw_at_locate: Number(yaw.toFixed(2)),
  pitch_at_locate: Number(pitch.toFixed(2)),
  walk_delta: null,
  ts: new Date().toISOString(),
  tag: 'vivo-vtable',
  cam_addr: camAddr,
  matrix_addr: matAddr,
};
fs.writeFileSync(path.join(PKGS, 'session.json'), JSON.stringify(session, null, 1));
fs.writeFileSync(CACHE, JSON.stringify({ pid, soBase: SO, camAddr, matrixAddr: matAddr, ts: Date.now() }));

console.log('★ 相机 0x' + camAddr.toString(16));
console.log(`  矩阵 0x${matAddr.toString(16)}  pos=(${matrix.p.map(v => v.toFixed(2)).join(', ')})`);
console.log(`  yaw=${yaw.toFixed(2)}  pitch=${pitch.toFixed(2)}`);
console.log(`  玩家约 (${(px / 10).toFixed(1)}m, ${(pz / 10).toFixed(1)}m)`);
console.log(`✓ session.json 已写入（免走动）　耗时 ${((Date.now() - t0) / 1000).toFixed(2)}s`);
