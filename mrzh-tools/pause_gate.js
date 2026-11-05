#!/usr/bin/env node
// pause_gate.js - P 键暂停闸门
//   按 P 暂停，再按 P 继续。监听用 PowerShell 轮询 GetAsyncKeyState（不消耗按键）。
//   用法：
//     const gate = require('./pause_gate.js');
//     gate.onPause(() => { /* 暂停瞬间要做的事，比如松开所有方向键 */ });
//     await gate.wait();        // 在循环里调用；暂停期间会一直卡在这里
'use strict';
const { spawn } = require('child_process');

const PSH = 'C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe';
const WATCHER = 'D:/workspace2/mrzh-tools/pause_watcher.ps1';
const sleep = ms => new Promise(r => setTimeout(r, ms));

let paused = false;
let proc = null;
let started = false;
let buf = '';
const listeners = [];

function firePause() {
  for (const fn of listeners) { try { fn(); } catch (e) {} }
}

function start() {
  if (started) return;
  started = true;
  try {
    proc = spawn(PSH, ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', WATCHER],
      { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true });
  } catch (e) {
    started = false;
    return;
  }
  proc.stdout.setEncoding('latin1');
  proc.stdout.on('data', (d) => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line !== 'TOGGLE') continue;
      paused = !paused;
      if (paused) {
        console.log('\n⏸  已暂停（按 P 继续）');
        firePause();
      } else {
        console.log('▶  继续运行');
      }
    }
  });
  proc.on('exit', () => { proc = null; started = false; });
  proc.on('error', () => { proc = null; started = false; });
}

// 暂停期间阻塞；未暂停时立即返回
async function wait() {
  start();
  while (paused) await sleep(150);
}

function onPause(fn) { listeners.push(fn); }
function isPaused() { return paused; }
function stop() { try { proc && proc.kill(); } catch (e) {} proc = null; started = false; }

module.exports = { wait, onPause, isPaused, stop };
