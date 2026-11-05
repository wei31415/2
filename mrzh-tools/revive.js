#!/usr/bin/env node
// revive.js - 死亡自救（严格按实测流程）
//   1. 按 F（放弃挣扎）
//   2. OCR 找「苏醒」按钮 → 点它的中心
//   3. OCR 找「随机苏醒点苏醒 / 默认苏醒点苏醒」按钮 → 点它的中心
//   4. 等 5 秒完全复活
//   5. 点右键：让模拟器隐藏光标（之后才能自由转视角）
// 全部用 OCR 给的中心坐标点击，不写死像素；「退回营地」「不在苏醒点范围内」一律不点。
'use strict';
const fs = require('fs');
const { execFileSync } = require('child_process');
const core = require('./mrzh_core.js');
const { Input, VK, INPUT_MODE } = require('./mrzh_input.js');

const PSH = 'C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe';
const OCR = 'D:/workspace2/mrzh-tools/ocr.ps1';
const PY = 'C:/Users/ADMIN/.dsh/dsh-runtimes/dsh-next-primary-runtime/dependencies/python/python.exe';
const CROP = 'D:/workspace2/mrzh-tools/crop_zoom.py';
const SHOT = 'D:/workspace2/tmp/revive_shot.png';
const CROP_SHOT = 'D:/workspace2/tmp/revive_crop.png';
const sleep = ms => new Promise(r => setTimeout(r, ms));
let frameSeq = 0;

function grab() {
  // 必须用 exec-out 直接取 PNG 字节：
  // 早先用 shell screencap + pull（且 stdio:ignore）时，pull 失败会被静默吞掉，
  // 结果读到的是上一张残缺 PNG。PNG 逐行编码，残缺文件仍能解出上半部分，
  // 于是 OCR 只认到部分屏幕、右下角按钮读不出来。
  const buf = execFileSync(core.ADB, ['-s', core.DEV, 'exec-out', 'screencap -p'],
    { encoding: 'buffer', maxBuffer: 64 * 1024 * 1024, timeout: 30000 });
  if (!buf || buf.length < 200 * 1024) throw new Error(`截图异常，只有 ${buf ? buf.length : 0} 字节`);
  if (buf[0] !== 0x89 || buf[1] !== 0x50) throw new Error('截图不是合法 PNG');
  fs.writeFileSync(SHOT, buf);
  // 每帧落盘留证：失败时可以直接看那一帧到底长什么样
  frameSeq++;
  try { fs.writeFileSync(`D:/workspace2/tmp/revive_${frameSeq}.png`, buf); } catch (e) {}
  return SHOT;
}

function ocrFile(path) {
  const out = execFileSync(PSH, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', OCR,
    '-Path', path, '-Json'], { encoding: 'utf8', timeout: 60000, maxBuffer: 8 * 1024 * 1024 });
  const s = out.trim();
  const i = s.indexOf('[');
  if (i < 0) return [];
  return JSON.parse(s.slice(i));
}

function ocrLines() {
  for (let attempt = 1; attempt <= 3; attempt++) {
    try { grab(); return ocrFile(SHOT); } catch (e) { if (attempt === 3) throw e; }
  }
  return [];
}

// 兜底：右下角裁出来放大 3 倍再 OCR（按钮字只有 21 像素高，放大后识别率完全不同）
function ocrBottomRightZoom() {
  const x0 = 900, y0 = 540, x1 = 1280, y1 = 720, scale = 3;
  try {
    execFileSync(PY, [CROP, SHOT, CROP_SHOT, String(x0), String(y0), String(x1), String(y1), String(scale)],
      { encoding: 'utf8', timeout: 60000 });
    const lines = ocrFile(CROP_SHOT);
    return lines.map(l => ({           // 坐标换算回整屏
      text: l.text,
      x0: x0 + Math.round(l.x0 / scale), y0: y0 + Math.round(l.y0 / scale),
      x1: x0 + Math.round(l.x1 / scale), y1: y0 + Math.round(l.y1 / scale),
      cx: x0 + Math.round(l.cx / scale), cy: y0 + Math.round(l.cy / scale),
      w: Math.round(l.w / scale), h: Math.round(l.h / scale),
    }));
  } catch (e) {
    return [];
  }
}

const norm = t => String(t || '').replace(/\s+/g, '');

// 死亡画面那个短按钮：「苏醒」
// ★ 不要要求整串匹配。实测 OCR 会把「默认苏醒点苏醒」的第 4 个字认成「旀」，
//   早先要求 includes('苏醒点苏醒')，于是每次都判"没找到"——这就是"第二次 OCR 总出错"的真因。
//   现在只用「关键字 + 宽度」判别：死亡屏按钮宽 44 px，苏醒点屏按钮宽 160 px，差得很开。
function isDeathButton(l) {
  const t = norm(l.text);
  return t.includes('苏醒') && !t.includes('范围') && !t.includes('营地')
    && !t.includes('昏迷') && l.w <= 120 && l.h <= 60;
}
// 第二屏那个长按钮：「随机苏醒点苏醒」/「默认苏醒点苏醒」（不依赖最后那个「苏」认对）
function isPointButton(l) {
  const t = norm(l.text);
  return t.includes('苏醒') && !t.includes('范围') && !t.includes('营地')
    && !t.includes('昏迷') && l.w > 120 && l.w < 300;
}

function tapLine(l) {
  execFileSync(core.ADB, ['-s', core.DEV, 'shell', `input tap ${l.cx} ${l.cy}`],
    { encoding: 'latin1', timeout: 20000 });
}

function report(lines) {
  return lines.slice(0, 4).map(l => norm(l.text).slice(0, 10)).join(' / ') || '(空)';
}

// 点击 → 复查 → 没反应就右键唤起光标再点（闭环）
// 返回 true 表示"按钮已经消失"，即这一步成功
async function clickUntilGone(inp, pred, name, tries = 8, fallback = null) {
  let tapped = 0, fbUsed = 0;
  for (let i = 1; i <= tries; i++) {
    let lines = [];
    try { lines = ocrLines(); } catch (e) {
      console.log(`  [${i}] 截图/OCR 失败（${e.message}），重试`);
      await sleep(1000);
      continue;
    }
    // 少于 3 行说明画面还没渲染完（过场/黑屏/加载），不算一次有效判定
    if (lines.length < 3) {
      console.log(`  [${i}] 画面未就绪（只识别到 ${lines.length} 行），重拍`);
      await sleep(900);
      continue;
    }
    // 先整屏 OCR；找不到就对右下角裁剪放大再 OCR（按钮字太小/半屏识别不到时靠它兜底）
    let hit = lines.filter(pred).sort((a, b) => (b.cx + b.cy) - (a.cx + a.cy))[0];
    if (!hit) {
      const zoom = ocrBottomRightZoom();
      const zh = zoom.filter(pred).sort((a, b) => (b.cx + b.cy) - (a.cx + a.cy))[0];
      if (zh) {
        console.log(`  [${i}] 整屏 ${lines.length} 行里没找到，但右下角放大后找到「${norm(zh.text)}」`);
        hit = zh;
      }
    }
    if (!hit) {
      if (tapped > 0) {
        console.log(`  [${i}] 「${name}」已消失 → 这一步成功`);
        return true;
      }
      // 触摸后端兜底：OCR 认不出来就按固定坐标点一次
      if (fallback && fbUsed < 2 && i >= 3 && INPUT_MODE === 'touch') {
        fbUsed++; tapped++;
        console.log(`  [${i}] OCR 没找到「${name}」→ 用固定坐标点一次（${fallback}）`);
        try { await inp.tapNamed(fallback); } catch (e) { console.log('      兜底点击失败: ' + e.message); }
        await sleep(1400);
        continue;
      }
      console.log(`  [${i}] 还没出现「${name}」，当前屏幕：${report(lines)}`);
      await sleep(1200);
      continue;
    }
    console.log(`  [${i}] 找到「${norm(hit.text)}」 中心(${hit.cx},${hit.cy}) → 点击`);
    tapLine(hit);
    tapped++;
    await sleep(1500);

    // 复查：按钮还在，说明这一下没生效
    let after = [];
    try { after = ocrLines(); } catch (e) { after = []; }
    let stillThere = after.some(pred);
    if (!stillThere) {
      const zoom = ocrBottomRightZoom();
      stillThere = zoom.some(pred);
    }
    if (!stillThere) {
      console.log(`  [${i}] 复查：按钮已消失 → 点击生效`);
      return true;
    }
    console.log(`  [${i}] 复查：按钮仍在 → 再点一次`);
    await sleep(300);
  }
  return false;
}

(async () => {
  console.log('=== 死亡自救：F → 苏醒 → 苏醒点苏醒 → 等5秒 → 右键 ===');
  const inp = new Input();
  if (!(await inp.start())) { console.log(JSON.stringify({ ok: false, why: '输入助手启动失败' })); process.exitCode = 1; return; }
  console.log('  抢焦点:', await inp.focus());
  await sleep(300);

  // 1) 按 F（放弃挣扎，离开倒地状态）
  if (INPUT_MODE === 'touch') {
    // ===== 触摸后端：复活封装成全固定坐标 + 固定间隔，不用 OCR =====
    console.log('  [1] 点「放弃挣扎」小房子');
    await inp.tapNamed('give_up');            // 小房子 (521,337)
    await sleep(3200);                        // 等死亡画面出来

    console.log('  [2] 点「苏醒」(835,483)');
    await inp.tapNamed('revive_btn');
    await sleep(2600);
    // 再补一次：万一第一次点早了没进死亡界面，这次正好命中；已经进了就落在同一位置
    await inp.tapNamed('revive_btn');
    await sleep(2600);

    console.log('  [3] 点「默认苏醒点苏醒」(838,483)');
    await inp.tapNamed('revive_point_btn');
    await sleep(2600);
    await inp.tapNamed('revive_point_btn');   // 补一次，防止第一次点在过场里
    await sleep(5200);                        // 复活读条

    console.log('  [4] 点屏幕中央关提示');
    await inp.tap('0D');
    await sleep(900);

    console.log('  [5] 回血 ×3');
    for (let i = 1; i <= 3; i++) {
      console.log(`      医疗箱 → 1 号格 回血 ${i}/3`);
      await inp.tap('31');
    }

    inp.stop();
    console.log(JSON.stringify({ ok: true }));
    return;
  } else {
    console.log('  [1] 按 F（放弃挣扎）');
    await inp.tap(VK.F);
  }
  await sleep(1500);

  // 2) OCR 找「苏醒」并点击
  console.log('  [2] OCR 找「苏醒」');
  let ok2 = await clickUntilGone(inp, isDeathButton, '苏醒', 8, 'revive_btn');
  if (!ok2) {
    // 可能已经过了死亡画面（例如点过一次后停在"选复活点"的地图界面）→ 只要长按钮已在就继续
    let lines = [];
    try { lines = ocrLines(); } catch (e) { lines = []; }
    if (lines.some(isPointButton)) {
      console.log('  [2] 没找到短按钮，但当前已在「苏醒点苏醒」界面 → 跳过第 2 步');
      ok2 = true;
    }
  }
  if (!ok2) {
    inp.stop();
    console.log(JSON.stringify({ ok: false, why: '没找到「苏醒」按钮' }));
    process.exitCode = 1;          // ★ 必须非 0：wlrun2 用退出码判定成败
    return;
  }
  await sleep(1600);

  // 3) OCR 找「随机/默认苏醒点苏醒」并点击
  console.log('  [3] OCR 找「苏醒点苏醒」');
  if (!(await clickUntilGone(inp, isPointButton, '苏醒点苏醒', 8, 'revive_point_btn'))) {
    inp.stop();
    console.log(JSON.stringify({ ok: false, why: '没找到「苏醒点苏醒」按钮' }));
    process.exitCode = 1;          // ★ 必须非 0
    return;
  }

  // 4) 等 5 秒完全复活
  console.log('  [4] 等 5 秒完全复活');
  await sleep(5000);

  // 5) 触摸后端无需切光标，跳过

  // 6) 按回车（关掉复活后的确认/提示）
  console.log('  [6] 按回车键');
  await inp.tap('0D');                 // VK_RETURN
  await sleep(4000);                   // 等 4 秒

  // 7) 回车 + 按 1 回血，重复 3 轮，每轮之间隔 6 秒
  console.log(INPUT_MODE === 'touch' ? '  [7] 医疗箱 → 1 号格 回血 ×3' : '  [7] 回车 + 1 回血 ×3（每轮隔 6 秒）');
  for (let i = 1; i <= 3; i++) {
    if (INPUT_MODE === 'touch') {
      console.log(`      医疗箱 → 1 号格 回血 ${i}/3`);
      await inp.tap('31');             // 触摸：开箱→1号格→6 秒读条
    } else {
      await inp.tap('0D');             // VK_RETURN
      await sleep(700);
      await inp.kd('31');              // VK_1 按下
      await sleep(120);
      await inp.ku('31');              // 松开
      console.log(`      回车 + 1 回血 ${i}/3`);
      if (i < 3) await sleep(6000);
    }
  }
  await sleep(300);

  inp.stop();
  console.log(JSON.stringify({ ok: true }));
})();
