#!/usr/bin/env node
// dash_report.js —— 采集脚本的"状态上报器"：把当前进度写成 state.json，供本地网页看板读取
// 设计原则：只写文件、不阻塞采集；任何异常都吞掉，绝不影响主流程
'use strict';
const fs = require('fs');
const path = require('path');

const STATE_PATH = 'D:\\workspace2\\mrzh-pkgs\\state.json';
const TRAIL_MAX = 180;          // 轨迹最多保留 180 个采样点（约 3 分钟 @1Hz）

let core = null;
let getSession = null;
let timer = null;
let lastWrite = 0;

const st = {
  ts: 0,
  map: '',
  type: '',
  status: 'idle',            // idle | walking | aiming | harvesting | reviving | paused | done
  round: 0,
  done: 0,
  skip: 0,
  player: null,              // [x, z] 单位：游戏单位（1 单位 = 0.1 m）
  yaw: 0,
  target: null,              // [x, z]
  targetIdx: 0,
  trail: [],                 // [[x,z], ...]
  points: [],                // [{id,x,z,state}]  state: todo | going | done
};

function write(force) {
  const now = Date.now();
  if (!force && now - lastWrite < 900) return;
  lastWrite = now;
  st.ts = now;
  try {
    const tmp = STATE_PATH + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(st));
    fs.renameSync(tmp, STATE_PATH);          // 原子替换，看板不会读到半个文件
  } catch (e) { }
}

function sample() {
  if (!core || !getSession) return;
  try {
    const s = getSession();
    if (!s) return;
    const pc = core.getPlayerAndCam(s);
    if (!pc) return;
    // getPlayerAndCam 返回的是相机；玩家 ≈ 相机（两者相差 3 m，看板这个尺度看不出来）
    st.player = [Math.round(pc.cx * 10) / 10, Math.round(pc.cz * 10) / 10];
    st.yaw = Math.round(pc.yaw * 10) / 10;
    const last = st.trail[st.trail.length - 1];
    if (!last || Math.hypot(last[0] - st.player[0], last[1] - st.player[1]) > 3) {
      st.trail.push(st.player);
      if (st.trail.length > TRAIL_MAX) st.trail.shift();
    }
    write(false);
  } catch (e) { }
}

const api = {
  init(c, getSess) {
    core = c; getSession = getSess;
    if (timer) clearInterval(timer);
    timer = setInterval(sample, 1000);
    if (timer.unref) timer.unref();
    write(true);
  },
  set({ map, type, round } = {}) {
    if (map !== undefined) st.map = map;
    if (type !== undefined) st.type = type;
    if (round !== undefined) st.round = round;
    write(true);
  },
  setPoints(list) {                 // [{id,x,z}]
    st.points = list.map(p => ({ id: p.id, x: p.x, z: p.z, state: 'todo' }));
    write(true);
  },
  setStatus(s) { if (st.status !== s) { st.status = s; write(true); } },
  setTarget(idx, x, z) {
    st.targetIdx = idx;
    st.target = (x === undefined) ? null : [x, z];
    for (const p of st.points) if (p.state === 'going') p.state = 'todo';
    if (idx) { const p = st.points.find(q => q.id === idx); if (p) p.state = 'going'; }
    write(true);
  },
  clearTarget() {
    st.target = null; st.targetIdx = 0;
    for (const p of st.points) if (p.state === 'going') p.state = 'todo';
    write(true);
  },
  markDone(id) { const p = st.points.find(q => q.id === id); if (p) p.state = 'done'; st.done++; write(true); },
  markSkip(id) { const p = st.points.find(q => q.id === id); if (p && p.state === 'going') p.state = 'todo'; st.skip++; write(true); },
  setCounts(done, skip) { st.done = done; st.skip = skip; write(true); },
  resetTrail() { st.trail = []; write(true); },
  stop() { if (timer) { clearInterval(timer); timer = null; } write(true); },
  _st: st,
};

module.exports = api;
