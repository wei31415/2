#!/usr/bin/env node
// wlrun2.js - 白名单巡回：走到点 → 按坐标找节点 → 站位 → 射线咬死 → F×2 + 长按左键6s（每2s重咬） → 下一个点
// 选目标只认白名单坐标（3 米内的场景节点），不做任何形状/高度猜测。
// 点上没有节点就直接跳过，不空挥。
// 用法:
//   node wlrun2.js              # 从最近的点开始，跑一遍全部
//   node wlrun2.js --only 3     # 只跑按距离排序后的第 3 个
//   node wlrun2.js --type stone # 只跑 type=stone 的点
//   node wlrun2.js --loop       # 跑完再从头
'use strict';
const fs = require('fs');
const path = require('path');
const { spawnSync, execFileSync } = require('child_process');
const core = require('./mrzh_core.js');
const { Input, VK } = require('./mrzh_input.js');
const aim = require('./mrzh_aim.js');
const gate = require('./pause_gate.js');   // P 键暂停：按 P 停，再按 P 继续

// 画面判死：右下角橙色纯色块（实测 死亡屏 91% / 世界内 0~2%），一次约 0.4 秒。
// 只在"视角连续没反应"这种可疑时刻才调用，平时不花时间。
const PY = 'C:/Users/ADMIN/.dsh/dsh-runtimes/dsh-next-primary-runtime/dependencies/python/python.exe';
const PROBE = 'D:/workspace2/mrzh-tools/screen_probe.py';
const PROBE_SHOT = 'D:/workspace2/tmp/wlrun_probe.png';
function screenDead() {
  try {
    const buf = execFileSync(core.ADB, ['-s', core.DEV, 'exec-out', 'screencap -p'],
      { encoding: 'buffer', maxBuffer: 64 * 1024 * 1024, timeout: 30000 });
    if (!buf || buf.length < 200 * 1024) return false;
    fs.writeFileSync(PROBE_SHOT, buf);
    const out = execFileSync(PY, [PROBE, '--quiet', PROBE_SHOT], { encoding: 'utf8', timeout: 30000 });
    return /VERDICT\s+ok/.test(out);
  } catch (e) { return false; }
}
// aimLock 里判定"疑似死亡"后置位，由主循环接手复活
let aimDead = false;

// 倒地判定参数：连续这么久坐标不动 → 按 S 3 秒验证；S 也推不动就判倒地
const DEAD_STUCK_MS = 10000;
const DEAD_S_PROBE_MS = 3000;
const DEAD_S_MIN_MOVE = 5;        // S 键 3 秒位移小于这个（0.5 米）视为推不动

const WL_PATH = 'D:/workspace2/mrzh-pkgs/whitelist_spawns.json';
const LOOP = process.argv.includes('--loop');
// 无限循环时的轮间隔（分钟）；0 = 不歇
const LOOP_GAP_MIN = (() => {
  const i = process.argv.indexOf('--loop-gap');
  const v = i > 0 ? parseFloat(process.argv[i + 1]) : 3;
  return Number.isFinite(v) ? v : 3;
})();
const ONLY = (() => { const i = process.argv.indexOf('--only'); return i > 0 ? parseInt(process.argv[i + 1], 10) : 0; })();
const TYPE = (() => { const i = process.argv.indexOf('--type'); return i > 0 ? process.argv[i + 1] : null; })();
const MAP = (() => { const i = process.argv.indexOf('--map'); return i > 0 ? process.argv[i + 1] : null; })();

const GAP_MIN = 6, GAP_MAX = 20;   // 玩家→目标表面 0.6~2.0 米
const ARRIVE = 40;                 // 到点：玩家水平距 ≤4.0 米（不站到石头上，留出俯仰角余量）
const MATCH = 30;                  // 坐标匹配容差 3.0 米
const HIT_MAX = 40;                // ★ 射线命中距离 ≤4.0 米才挖
const CAM_BACK = 22;               // 相机在玩家身后约 2.2 米

const norm = a => { while (a > 180) a -= 360; while (a < -180) a += 360; return a; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const releaseAll = async (inp) => { for (const k of ['W', 'A', 'S', 'D']) await inp.ku(VK[k]); };

// ---------- 绕行记忆（跨点位共享：同一处卡点不再从第 1 级重来，且自动换边）----------
const BLOCK_MEM = [];
const MEM_R = 80;          // 8 米内视为同一片障碍（侧移一步就是 2~4.5 米，半径必须比它大）
const MEM_TTL = 90000;     // 记忆寿命 90 秒
const MEM_FAR = 150;       // 离开卡点 15 米以上才忘掉

function memNearest(x, z) {
  const now = Date.now();
  let best = null, bd = 1e9;
  for (const m of BLOCK_MEM) {
    if (now - m.t > MEM_TTL) continue;
    const d = Math.hypot(m.x - x, m.z - z);
    if (d < MEM_R && d < bd) { bd = d; best = m; }
  }
  return best;
}
function memRecord(x, z, side, level) {
  const now = Date.now();
  const m = memNearest(x, z);
  if (m) { m.x = x; m.z = z; m.side = side; m.level = level; m.t = now; }
  else BLOCK_MEM.push({ x, z, side, level, t: now });
  while (BLOCK_MEM.length > 24) BLOCK_MEM.shift();
}
function memPrune(x, z) {
  const now = Date.now();
  for (let i = BLOCK_MEM.length - 1; i >= 0; i--) {
    const m = BLOCK_MEM[i];
    if (now - m.t > MEM_TTL || Math.hypot(m.x - x, m.z - z) > MEM_FAR) BLOCK_MEM.splice(i, 1);
  }
}

// 侧移：按住 A/D + 连点跳跃，按"实际走出多少米"停，不是按固定时间
async function strafe(inp, s, dirKey, meters, maxMs = 2400) {
  const a = core.getPlayerAndCam(s);
  if (!a) return 0;
  const ax = a.cx, az = a.cz;
  await inp.kd(VK[dirKey]);
  let moved = 0;
  const t0 = Date.now();
  while (Date.now() - t0 < maxMs) {
    await inp.tap(VK.SPACE);
    await sleep(170);
    const b = core.getPlayerAndCam(s);
    if (!b) continue;
    moved = Math.hypot(b.cx - ax, b.cz - az);
    if (moved >= meters * 10) break;
  }
  await inp.ku(VK[dirKey]);
  return moved;
}

// ---------- 寻路：鼠标转视角 → 按死 W + 连点跳跃；坐标不动判卡住 ----------
async function navTo(inp, s, X, Z, stopPlayer, maxSteps = 240) {
  const stopCam = stopPlayer + CAM_BACK;
  let hist = [], walking = false, sideFlip = false;
  // 连续卡住计数：只要距目标没有实质进展就只增不减，防止在 1~2 级之间反复
  let stuckRun = 0, bestD = 1e9, detourSide = 0;
  // 转向保底计数：连续"转了没反应"次数 / 已右键切换次数
  let turnStuck = 0, turnFix = 0;
  const clearHist = () => { hist = []; };
  let lastMoveAt = Date.now(), prevPos = null;
  for (let step = 1; step <= maxSteps; step++) {
    await gate.wait();
    const pc = core.getPlayerAndCam(s);
    if (!pc) { await sleep(80); continue; }
    if (prevPos && Math.hypot(pc.cx - prevPos.x, pc.cz - prevPos.z) > 1.5) lastMoveAt = Date.now();
    prevPos = { x: pc.cx, z: pc.cz };
    // ---- 倒地判定：卡死 >10 秒，且按 S 3 秒也推不动 ----
    if (Date.now() - lastMoveAt > DEAD_STUCK_MS) {
      console.log(`  ？连续 ${(DEAD_STUCK_MS / 1000).toFixed(0)} 秒坐标不动 → 按 S ${(DEAD_S_PROBE_MS / 1000).toFixed(0)} 秒验证`);
      await releaseAll(inp); walking = false;
      const p0 = core.getPlayerAndCam(s);
      await inp.hold(VK.S, DEAD_S_PROBE_MS);
      await sleep(400);
      const p1 = core.getPlayerAndCam(s);
      const moved = (p0 && p1) ? Math.hypot(p1.cx - p0.cx, p1.cz - p0.cz) : 0;
      console.log(`     S 键位移 ${moved.toFixed(1)} 单位（判定线 ${DEAD_S_MIN_MOVE}）`);
      if (moved < DEAD_S_MIN_MOVE) {
        console.log('  ★ 判定倒地：卡死且 S 键无位移');
        await releaseAll(inp);
        return 'dead';
      }
      lastMoveAt = Date.now();
      clearHist();
      continue;
    }
    const d = Math.hypot(X - pc.cx, Z - pc.cz);
    if (d <= stopCam) {
      if (walking) await inp.ku(VK.W);
      console.log(`  ✓ 到点（玩家≈${((d - CAM_BACK) / 10).toFixed(2)}m）`);
      return 'ok';
    }
    const TOUCH = (require('./mrzh_input.js').INPUT_MODE === 'touch');
    const heading = Math.atan2(X - pc.cx, Z - pc.cz) * 180 / Math.PI;
    const err = norm(heading - pc.yaw);
    if (TOUCH) {
      // ★ 触摸：和键鼠版同样的思路 —— 先转视角对准目标，再往前推杆。
      //   这样人物永远朝前跑（不会出现"倒着走"），而且前进方向就是奔跑。
      const ae = Math.abs(err);
      if (ae > 25) {
        // 偏差大：先停下来把视角转正，再往前走（避免斜着/倒着跑）
        if (walking) { await inp.ku(VK.W); walking = false; }
        await inp.move(clamp(err * 3.45, -280, 280), 0);   // 触摸横滑 ≈0.29°/px
        await sleep(140);
        clearHist();
        continue;
      }
      if (ae > 6) {
        // 偏差小：边走边微调视角（摇杆不松），行进去向会自然跟着转过去
        await inp.move(clamp(err * 3.45, -90, 90), 0);
      }
      await inp.setStickAngle(0);   // 摇杆正前推（触发奔跑）
      walking = true;
    }
    // （下面这行不再需要：触摸模式的 err 已在上方算过）
    if (!TOUCH && Math.abs(err) > 4) {
      if (walking) { await inp.ku(VK.W); walking = false; }
      const yawBefore = pc.yaw;
      await inp.move(clamp(err * 3.7, -170, 170), 0);
      await sleep(130);
      // 转向保底：转了没反应。连续 4 次就不该再当成"光标状态问题"，
      // 而是先怀疑死了（挖矿被打死时尸体也转不动）→ 画面确认 → 交给主循环复活。
      const pcT = core.getPlayerAndCam(s);
      if (pcT && Math.abs(norm(pcT.yaw - yawBefore)) < 0.3) {
        turnStuck++;
        if (turnStuck >= 4) {
          console.log(`  ${step}: 转向连续 ${turnStuck} 次没反应 → 怀疑已死，画面确认…`);
          if (screenDead()) {
            console.log(`  ★ 画面确认：已死亡 → 返回 dead，交给主循环复活`);
            await releaseAll(inp);
            return 'dead';
          }
          console.log('     画面没有死亡按钮 → 继续按光标问题处理');
        }
        if (turnStuck >= 8) {
          console.log('  ✗ 视角锁死 → 放弃这个点');
          await releaseAll(inp);
          return 'fail';
        }
      } else if (pcT) {
        turnStuck = 0;
      }
      clearHist();
      continue;
    }
    hist.push({ x: pc.cx, z: pc.cz, t: Date.now() });
    while (hist.length > 8) hist.shift();
    if (walking && hist.length >= 4) {
      const a = hist[0], b = hist[hist.length - 1];
      if (b.t - a.t >= 850 && Math.hypot(b.x - a.x, b.z - a.z) < 4) {
        await inp.ku(VK.W); walking = false; clearHist();
        const cur = { x: b.x, z: b.z };
        const m = memNearest(cur.x, cur.z);
        stuckRun++;
        // 距目标有实质进展（比本点历史最好成绩再近 5 米）才允许清零
        if (d < bestD - 50) { bestD = d; stuckRun = 1; }
        else if (d < bestD) bestD = d;
        // 级数 = max(记忆里的级数+1, 连续卡住次数)，绝不回落
        let level = Math.max(m ? m.level + 1 : 1, stuckRun);
        // 认死一边：只有同一侧升到 4 级以上才换边（换边是最后手段，不是每次都用）
        let useSideCache;
        if (m && level >= 4) useSideCache = -m.side;
        else useSideCache = m ? m.side : detourSide;
        if (!useSideCache) { sideFlip = !sideFlip; useSideCache = sideFlip ? 1 : -1; detourSide = useSideCache; }
        const useSide = useSideCache;
        if (level > 6) {
          console.log(`  ✗ 卡点 (${cur.x.toFixed(0)}, ${cur.z.toFixed(0)}) 已升到第 ${level} 级 → 放弃这个点`);
          await releaseAll(inp);
          return 'fail';
        }
        memRecord(cur.x, cur.z, useSide, level);
        const dirKey = useSide > 0 ? 'D' : 'A';
        const sideCN = useSide > 0 ? '右' : '左';
        console.log(`  ${step}: 卡住 (${cur.x.toFixed(0)}, ${cur.z.toFixed(0)}) ` +
          (m ? `← 记忆命中（上次第${m.level}级走${m.side > 0 ? '右' : '左'}）→ 第${level}级走${sideCN}`
             : `→ 新卡点，第${level}级走${sideCN}`));
        if (level === 1) {
          await strafe(inp, s, dirKey, 1.2);
        } else if (level === 2) {
          await strafe(inp, s, dirKey, 2.5);
        } else if (level === 3) {
          await strafe(inp, s, dirKey, 2.5);
          await inp.kd(VK.S); await sleep(300); await inp.ku(VK.S);
        } else if (level === 4) {
          await strafe(inp, s, dirKey, 4.0, 3200);
        } else {
          console.log(`     第 5 级：转 ${useSide > 0 ? '+' : '−'}60° 走 3 米再回正`);
          await inp.move(clamp(useSide * 60 * 3.7, -220, 220), 0);
          await sleep(200);
          const t0 = Date.now();
          await inp.kd(VK.W);
          while (Date.now() - t0 < 2200) { await inp.tap(VK.SPACE); await sleep(200); }
          await inp.ku(VK.W);
        }
        const after = core.getPlayerAndCam(s);
        if (after) console.log(`     绕行实际位移 ${Math.hypot(after.cx - b.x, after.cz - b.z).toFixed(1)} 单位`);
        await sleep(180);
        continue;
      }
    }
    if (step % 20 === 1) memPrune(pc.cx, pc.cz);
    if (!TOUCH) await inp.kd(VK.W);   // 触摸模式：方向已由 setStickAngle 给好，不能再用 W（那是正上）
    walking = true;
    await inp.tap(VK.SPACE);
    if (step % 8 === 1) console.log(`  ${step}: 玩家≈${((d - CAM_BACK) / 10).toFixed(2)}m` +
      (TOUCH ? `  yaw=${pc.yaw.toFixed(0)}° 偏差=${err.toFixed(0)}°` : ''));
    await sleep(260);
  }
  if (walking) await inp.ku(VK.W);
  await releaseAll(inp);
  return 'fail';
}

function makeReader(s) {
  const st = { cache: null, at: 0, nodes: null, pc: null };
  st.refresh = function (force) {
    if (!force && st.cache && Date.now() - st.at < 2000) return st.cache;
    st.pc = core.getPlayerAndCam(s);
    if (!st.pc) return st.cache;
    const buf = aim.dumpScene();
    if (!buf) return st.cache;
    st.nodes = aim.parseNodes(buf);
    const pid = aim.playerNodeId(st.nodes, st.pc);
    const P = pid === null ? null : st.nodes.find(n => n.id === pid);
    st.cache = P ? { x: P.p[0], y: P.p[1], z: P.p[2], id: P.id }
      : { x: st.pc.px, y: st.pc.cy, z: st.pc.pz, id: null };
    st.at = Date.now();
    return st.cache;
  };
  return st;
}

// 严格按坐标找节点：XZ 距离 < MATCH 单位，取最近
function nodeAt(nodes, pc, X, Z) {
  const sc = aim.filterScenery(nodes, pc);
  const pid = aim.playerNodeId(sc, pc);
  return sc.filter(n => n.id !== pid)
    .map(n => ({ n, d: Math.hypot(n.p[0] - X, n.p[2] - Z) }))
    .filter(o => o.d <= MATCH)
    .sort((a, b) => a.d - b.d)[0] || null;
}

// 按坐标找回同一个物体：石头走近会切近景 LOD，对象池会给新 id（实测同一块石头
// 0xf276 → 0x9a52、0xf25d → 0xece，位置与包围盒指纹完全一致）。所以绝不能用 id 认目标。
function findSameStone(nodes, T) {
  let best = null, bd = 1e9;
  for (const n of nodes) {
    const d = Math.hypot(n.p[0] - T.p[0], n.p[2] - T.p[2]);
    if (d < 20 && d < bd) { bd = d; best = n; }
  }
  return best || T;
}

async function standoff(inp, s, pr, T) {
  for (let k = 1; k <= 12; k++) {
    pr.refresh(true);
    const Tn = findSameStone(pr.nodes, T);
    const P = pr.cache;
    if (!P) return null;
    const gap = aim.distPointToOBB(Tn, [P.x, P.y, P.z]);
    console.log(`    站位 ${k}: 表面距 ${(gap / 10).toFixed(2)}m${gap === 0 ? '（在盒子里）' : ''}`);
    if (gap >= GAP_MIN && gap <= GAP_MAX) return gap;
    const err = norm(Math.atan2(Tn.p[0] - pr.pc.cx, Tn.p[2] - pr.pc.cz) * 180 / Math.PI - pr.pc.yaw);
    if (Math.abs(err) > 5) { await inp.move(clamp(err * 3.7, -170, 170), 0); await sleep(140); continue; }
    if (gap < GAP_MIN) { await inp.kd(VK.S); await sleep(210); await inp.ku(VK.S); }
    else { await inp.kd(VK.W); await sleep(210); await inp.ku(VK.W); }
    await sleep(150);
  }
  await releaseAll(inp);
  return null;
}

async function aimLock(inp, s, pr, T) {
  // 内部只瞄一次就验证一次：重试由外面的"调位置"循环负责，避免重复 dump 拖时间
  for (let attempt = 1; attempt <= 1; attempt++) {
    pr.refresh(true);
    const Tn = findSameStone(pr.nodes, T);
    const aY = Tn.p[1] + (Tn.mx[1] + Tn.mn[1]) / 2;
    // 自适应增益：不同包/不同模拟器缩放下的鼠标灵敏度差 3 倍（官方包 ~3.7 px/度，vivo ~10~12 px/度），
    // 写死增益必有一边震荡或过慢。这里每转一次就用"实际转了多少度"反推像素/度，按 75% 目标修正。
    let pxPerDegYaw = 8, pxPerDegPitch = 8;
    let noResp = 0;                 // 视角连续没反应计数
    for (let k = 1; k <= 14; k++) {
      await gate.wait();
      const pc = core.getPlayerAndCam(s);
      if (!pc) { await sleep(80); continue; }
      const vx = Tn.p[0] - pc.cx, vy = aY - pc.cy, vz = Tn.p[2] - pc.cz;
      const dh = Math.hypot(vx, vz);
      const B = Math.atan2(vx, vz) * 180 / Math.PI;
      const Pp = clamp(Math.atan2(vy, dh) * 180 / Math.PI, -52, 42);
      const ey = norm(B - pc.yaw), ep = Pp - pc.pitch;
      if (Math.abs(ey) < 0.25 && Math.abs(ep) < 0.25) break;
      const dx = clamp(ey * 0.75 * pxPerDegYaw, -900, 900);
      const dy = clamp(-ep * 0.75 * pxPerDegPitch, -400, 400);
      const yawBefore = pc.yaw, pitchBefore = pc.pitch;
      await inp.move(dx, dy);
      await sleep(120);
      const pc2 = core.getPlayerAndCam(s);
      if (pc2) {
        const dYaw = Math.abs(norm(pc2.yaw - yawBefore));
        const dPit = Math.abs(pc2.pitch - pitchBefore);
        if (Math.abs(ey) > 1 && Math.abs(dx) > 5) {
          if (dYaw > 0.15) {
            noResp = 0;
            const m = Math.abs(dx) / dYaw;                 // 实测像素/度
            if (m > 0.5 && m < 80) pxPerDegYaw = 0.5 * pxPerDegYaw + 0.5 * m;
          } else {
            noResp++;
            // 连续 4 次转不动：先怀疑死了（挖矿被打死时尸体转不动），画面确认后再决定
            if (noResp >= 4) {
              console.log(`      视角连续 ${noResp} 次没反应 → 怀疑已死，画面确认…`);
              if (screenDead()) {
                console.log('      ★ 画面确认：已死亡');
                aimDead = true;
                return null;
              }
              console.log('         画面没有死亡按钮 → 按光标问题处理');
            }
            // 触摸后端无光标可隐藏，这里不再做右键重试
          }
        }
        if (Math.abs(ep) > 1 && Math.abs(dy) > 5 && dPit > 0.1) {
          const m = Math.abs(dy) / dPit;
          if (m > 0.5 && m < 80) pxPerDegPitch = 0.5 * pxPerDegPitch + 0.5 * m;
        }
      }
    }
    await sleep(180);
    pr.refresh(true);
    const { hits } = aim.crosshairHit(pr.nodes, pr.pc);
    if (hits[0]) console.log(`      射线最近命中 0x${hits[0].node.id.toString(16)} ${hits[0].node.fp} ${(hits[0].dist / 10).toFixed(2)}m`);
    // 命中判定按坐标认，不按 id：石头走近会切近景 LOD，对象池给它换新 id（实测 0xf276 → 0x9a52，
    // 位置与指纹完全一致）。死认旧 id 会把已经指在鼻子尖上的目标判成"没咬住"。
    const self = hits.find(h => Math.hypot(h.node.p[0] - Tn.p[0], h.node.p[2] - Tn.p[2]) < 20);
    if (self && self.dist <= HIT_MAX) {
      console.log(`      ✓ 射线穿过目标，命中距离 ${(self.dist / 10).toFixed(2)}m ≤ ${(HIT_MAX / 10).toFixed(0)}m`);
      return self.dist;
    }
    if (self) console.log(`      △ 射线穿过目标，但命中距离 ${(self.dist / 10).toFixed(2)}m > ${(HIT_MAX / 10).toFixed(0)}m → 不算咬死`);
    else console.log('      → 没咬住，补正');
  }
  return null;
}

async function swing(inp, s, pr, T) {
  await inp.tap(VK.F); console.log('      F 1/2');
  await sleep(400);
  await inp.tap(VK.F); console.log('      F 2/2');
  await sleep(600);
  // ★ 触摸后端：按住拳头时视角拖拽不生效（实测 Δyaw=0），
  //   所以改成「分段按住」，在两段之间的空档里重新咬住目标，累计按满 6 秒。
  if (require('./mrzh_input.js').INPUT_MODE === 'touch') {
    // 触摸：按住拳头时视角拖拽无效，所以只在中点（第 3 秒）松手死咬一次，再按满剩下的 3 秒
    console.log('      触摸长按 6s：第 3 秒松手死咬一次');
    await inp.ldown();
    await sleep(3000);
    await inp.lup();
    const d = await aimLock(inp, s, pr, T);
    console.log('        3s 处咬住一次' + (d ? `（${(d / 10).toFixed(2)}m）` : '（未咬住）'));
    if (!aimDead) {
      await sleep(250);
      await inp.ldown();
      await sleep(2800);
      await inp.lup();
    }
    console.log('      长按结束 → 下一个点');
    return;
  }

  // 采集 = 长按左键 6 秒；按住期间每 2 秒重新咬住一次目标（准心会飘）
  const HOLD_MS = 6000, REAIM_MS = 2000;
  console.log(`      长按左键 ${HOLD_MS / 1000}s，每 ${REAIM_MS / 1000}s 重新咬住`);
  await inp.ldown();
  try {
    const t0 = Date.now();
    let nextAim = REAIM_MS, n = 0;
    while (true) {
      const el = Date.now() - t0;
      if (el >= HOLD_MS) break;
      await sleep(Math.min(300, HOLD_MS - el));
      const now = Date.now() - t0;
      if (now >= nextAim && now < HOLD_MS) {
        nextAim += REAIM_MS;
        n++;
        const d = await aimLock(inp, s, pr, T);
        console.log(`        咬住 ${n} 次（${(now / 1000).toFixed(1)}s）` + (d ? `（${(d / 10).toFixed(2)}m）` : '（未咬住）'));
        if (aimDead) break;
      }
    }
  } finally {
    await inp.lup();
  }
  console.log('      长按结束 → 下一个点');
}

function runNode(script, args = []) {
  const r = spawnSync(process.execPath, [script, ...args],
    { cwd: __dirname, stdio: 'inherit', timeout: 600000 });
  return r.status === 0;
}

(async () => {
  let s = core.loadSession();
  if (!s) return console.log('没有 session.json');
  if (String(core.getPid()) !== String(s.pid)) return console.log('★ pid 变了，要重新定位');

  const wlAll = JSON.parse(fs.readFileSync(WL_PATH, 'utf8').replace(/^\uFEFF/, ''));
  const wl = wlAll.filter(w => (TYPE ? (w.type || 'unknown') === TYPE : true)
                            && (MAP ? w.map === MAP : true));
  const inp = new Input();
  console.log('  输入后端: ' + (require('./mrzh_input.js').INPUT_MODE || 'legacy'));
  if (!(await inp.start())) return console.log('★ 输入助手失败');
  let pr = makeReader(s);
  gate.onPause(() => { releaseAll(inp); });

  // ---- 看板上报：把进度写进 state.json，本地网页看板（dash_server.js）读它 ----
  const dash = require('./dash_report.js');
  dash.init(core, () => s);
  dash.set({ map: MAP || '', type: TYPE || '' });

  // 复活 + 重新定位，成功返回新 session（顺便重建节点读取器，否则还拿着旧地址）
  async function reviveAndRelocate() {
    console.log('\n########## 判定倒地 → 复活流程 ##########');
    dash.setStatus('reviving');
    // ★ minitouch 是单客户端 socket：父进程不松手，子进程连不上（会报 banner 超时）
    try { await releaseAll(inp); } catch (e) { }
    inp.stop();
    let okRevive = false;
    try {
      okRevive = runNode(path.join(__dirname, 'revive.js'));
    } finally {
      const re = await inp.start();          // 无论子进程成败都要把输入连回来
      if (!re) console.log('  ✗ 复活后输入重连失败');
    }
    if (!okRevive) { console.log('  ✗ 复活失败'); return null; }
    console.log('  重新定位（复活会传送到苏醒点，相机地址与位置都变了）');
    if (!runNode(path.join(__dirname, 'camloc_vt.js'))) { console.log('  ✗ 复活后定位失败'); return null; }
    const ns = core.loadSession();
    if (!ns) return null;
    s = ns;
    dash.resetTrail();
    pr = makeReader(s);            // ★ 必须重建：旧 reader 闭包里是旧 session
    return ns;
  }

  let P = pr.refresh(true);
  if (!P) return console.log('★ 读不到玩家位置');
  console.log(`玩家 (${P.x.toFixed(0)}, ${P.z.toFixed(0)})   白名单 ${wl.length} 个点${TYPE ? '（type=' + TYPE + '）' : ''}${MAP ? '（map=' + MAP + '）' : ''}`);

  const order = wl.map((w, i) => ({ w, i, d: Math.hypot(w.x - P.x, w.z - P.z) })).sort((a, b) => a.d - b.d);
  order.forEach((o, k) => console.log(`  ${k + 1}. ${o.w.type || 'unknown'} (${o.w.x}, ${o.w.z})  ${(o.d / 10).toFixed(1)}m`));
  dash.setPoints(order.map((o, k) => ({ id: k + 1, x: o.w.x, z: o.w.z })));

  // ★ 贪心最近点：每采完一处，下一次挑"离当前位置最近且不在冷却"的点
  const COOLDOWN_MS = 2 * 60000;                 // 每个点采完冷却 2 分钟
  const idxOf = new Map(order.map((o, k) => [o.w, k + 1]));
  const lastMs = w => {
    const t = w.lastAt ? Date.parse(w.lastAt) : 0;
    return Number.isFinite(t) ? t : 0;
  };
  const remainMs = w => COOLDOWN_MS - (Date.now() - lastMs(w));

  async function pickNext() {
    const p = pr.refresh(true) || P;             // 用当前位置算距离
    let best = null;
    for (const w of wl) {
      if (ONLY && idxOf.get(w) !== ONLY) continue;
      if (remainMs(w) > 0) continue;             // 还在冷却
      const d = Math.hypot(w.x - p.x, w.z - p.z);
      if (!best || d < best.d) best = { w, d };
    }
    return best;
  }

  let round = 0, doneCount = 0, skipCount = 0;
  let harvestSinceHeal = 0;            // 距上次回血已采了几个点
  const HEAL_EVERY = 5;                // 每采 5 个点，原地回血一次
  do {
    round++;
    while (true) {
      const pick = await pickNext();
      if (!pick) {
        const waits = wl.filter(x => (!ONLY || idxOf.get(x) === ONLY) && remainMs(x) > 0).map(remainMs);
        if (!waits.length) break;                // 没有点位了
        const wait = Math.min(...waits) + 500;
        console.log(`\n---- 所有点位都在冷却，等 ${(wait / 1000).toFixed(0)} 秒 ----`);
        if (!LOOP && wait > 60000) { console.log('---- 单轮模式：要等超过 60 秒，直接结束 ----'); break; }
        await releaseAll(inp);
        await sleep(wait);
        continue;
      }
      const { w, d } = pick;
      const k = idxOf.get(w) - 1;
      console.log(`\n======== 第 ${round} 轮 / 点 ${k + 1}/${order.length}：${w.type || 'unknown'} (${w.x}, ${w.z})  最近 ${(d / 10).toFixed(1)}m ========`);
      dash.set({ round }); dash.setTarget(k + 1, w.x, w.z); dash.setStatus('walking');

      let reached = await navTo(inp, s, w.x, w.z, ARRIVE);
      await releaseAll(inp);
      P = pr.refresh(true) || P;   // 更新当前位置，供下一次贪心选点
      await sleep(300);
      // 倒地（navTo 判定 / 瞄准时视角连续没反应确认）→ 复活 → 重跑这个点
      if (reached === 'dead' || aimDead) {
        aimDead = false;
        if (!(await reviveAndRelocate())) {
          console.log('  ✗ 复活或定位失败 → 跳过这个点');
          skipCount++;
          dash.markSkip(k + 1);
          continue;
        }
        console.log('  ✓ 复活并重新定位完成 → 重跑这个点');
        continue;                  // 冷却未动，pickNext 会再挑到它
      }
      if (reached !== 'ok') {
        console.log('  ✗ 没走到点位 → 跳过（不动手）');
        skipCount++;
        w.lastAt = new Date().toISOString();
        try { fs.writeFileSync(WL_PATH, JSON.stringify(wlAll, null, 1)); } catch (e) {}
        continue;
      }

      // 场景节点是流式加载的：到点后要等模型进内存，重试读 3 次
      dash.setStatus('aiming');
      let hit = null;
      for (let tryNo = 1; tryNo <= 3; tryNo++) {
        pr.refresh(true);
        hit = nodeAt(pr.nodes, pr.pc, w.x, w.z);
        console.log(`    读取 ${tryNo}/3：${(MATCH / 10).toFixed(0)}m 内${hit ? '有节点 0x' + hit.n.id.toString(16) + '（差 ' + (hit.d / 10).toFixed(2) + 'm）' : '没节点'}`);
        if (hit) break;
        await sleep(1200);
      }
      if (!hit) {
        console.log(`  ✗ 连续 3 次读到 ${(MATCH / 10).toFixed(0)}m 内没有节点 → 跳过（不空挥）`);
        skipCount++;
        dash.markSkip(k + 1);
        w.lastAt = new Date().toISOString();
        try { fs.writeFileSync(WL_PATH, JSON.stringify(wlAll, null, 1)); } catch (e) {}
        continue;
      }
      const T = hit.n;
      console.log(`  节点 0x${T.id.toString(16)}  指纹 ${T.fp}  与白名单坐标差 ${(hit.d / 10).toFixed(2)}m`);
      // 站位已停用：实测 8 个点全部空转满 12 轮（约 100 秒/轮纯浪费），且在包围盒膨胀时
      // 会把人一路推进石头内部、导致俯仰角超限。定位靠的是 ARRIVE=40 停在 4 米外，
      // 距离不够由下面"调位置再试"补 —— 那条才是真正起作用的。
      // const g = await standoff(inp, s, pr, T);
      // if (g === null) console.log('  △ 站位没进 0.6~2.0m 窗口');
      // 射线没进 4 米 → 调位置再试，不许直接放弃
      let hitDist = null;
      for (let adj = 1; adj <= 8; adj++) {
        hitDist = await aimLock(inp, s, pr, T);
        if (hitDist) break;
        if (aimDead) break;          // 瞄准时确认已死 → 跳出，交给主循环复活
        pr.refresh(true);
        const Tn = findSameStone(pr.nodes, T);
        // 先把视角对准目标水平方向
        for (let t = 0; t < 4; t++) {
          const pc = core.getPlayerAndCam(s);
          const err = norm(Math.atan2(Tn.p[0] - pc.cx, Tn.p[2] - pc.cz) * 180 / Math.PI - pc.yaw);
          if (Math.abs(err) < 5) break;
          await inp.move(clamp(err * 3.7, -170, 170), 0);
          await sleep(130);
        }
        console.log(`    调整位置 ${adj}/8：朝目标推一步再重瞄`);
        await inp.kd(VK.W); await sleep(300); await inp.ku(VK.W);
        await sleep(250);
      }
      if (!hitDist) {
        // 先确认是不是死了（点 1 那种：站在尸体上瞄不中，8 次调位置全废）
        if (aimDead || screenDead()) {
          aimDead = false;
          console.log('  ★ 画面确认：已死亡 → 复活后重跑这个点');
          if (await reviveAndRelocate()) { continue; }
          console.log('  ✗ 复活或定位失败 → 跳过这个点');
        }
        console.log(`  ✗ 调了 8 次位置，射线命中距离仍在 ${(HIT_MAX / 10).toFixed(0)}m 外 → 跳过`);
        skipCount++;
        dash.markSkip(k + 1);
        w.lastAt = new Date().toISOString();
        try { fs.writeFileSync(WL_PATH, JSON.stringify(wlAll, null, 1)); } catch (e) {}
        continue;
      }
      await inp.kd(VK.W); await sleep(110); await inp.ku(VK.W); await sleep(300);
      dash.setStatus('harvesting');
      await swing(inp, s, pr, T);
      dash.setStatus('aiming');
      if (aimDead) {                 // 采集过程中确认已死 → 也算这一轮结束，去复活
        aimDead = false;
        if (await reviveAndRelocate()) { continue; }
      }
      doneCount++;
      dash.markDone(k + 1);
      // 每采集 HEAL_EVERY 个点：原地「回车 → 按 2」回血，然后继续采集
      harvestSinceHeal++;
      if (harvestSinceHeal >= HEAL_EVERY) {
        harvestSinceHeal = 0;
        if (require('./mrzh_input.js').INPUT_MODE === 'touch') {
          // 触摸：点医疗箱 → 点 1 号格（随身医疗箱）→ 内部已经等满 6 秒读条
          console.log(`\n  ♥ 已连采 ${HEAL_EVERY} 个点 → 原地回血（医疗箱 → 1 号格）`);
          await inp.tap('31');
          console.log('      回血读条结束 → 继续采集');
        } else {
          console.log(`\n  ♥ 已连采 ${HEAL_EVERY} 个点 → 原地回血（回车 → 2）`);
          await inp.tap('0D');                 // VK_RETURN
          await sleep(700);
          await inp.kd('32');                  // VK_2 按下
          await sleep(120);                    // 保持 120ms
          await inp.ku('32');                  // 松开
          console.log('      回血完成 → 原地等 6 秒再继续采集');
          await sleep(6000);
        }
      }
      w.lastAt = new Date().toISOString();
      w.lastResult = 'swung';
      try { fs.writeFileSync(WL_PATH, JSON.stringify(wlAll, null, 1)); } catch (e) {}
      if (ONLY) break;             // 只跑指定点：跑完就结束
    }
    // 无限循环：本轮结束后歇一会再开下一轮（否则会立刻重扫还在刷新冷却里的点，白烧时间）
    if (LOOP) {
      const gapMs = Math.max(0, LOOP_GAP_MIN) * 60000;
      console.log(`\n---- 第 ${round} 轮结束：采集 ${doneCount} 个 / 跳过 ${skipCount} 个 ----`);
      if (gapMs > 0) {
        console.log(`---- 歇 ${LOOP_GAP_MIN} 分钟后开始下一轮（等资源刷新）----`);
        await sleep(gapMs);
      } else {
        console.log('---- 立即开始下一轮 ----');
      }
      await releaseAll(inp);
    }
  } while (LOOP);

  dash.setStatus('done');
  dash.stop();
  await releaseAll(inp);
  inp.stop();
  console.log(`\n======== 跑完：采集 ${doneCount} 个点，跳过 ${skipCount} 个点（无节点） ========`);
})();
