#!/usr/bin/env node
// mt_input.js —— 触摸输入后端：接口与 mrzh_input.js 的 Input 完全一致，
// 内部把「键鼠」翻译成 minitouch 的摇杆/滑屏/点按。
//   左摇杆 = 触点 0（按住不放，方向为相机相对）
//   视角拖拽 = 触点 1（每次 move 都是一次完整滑动后抬起）
//   采集/攻击 = 右下拳头按钮
'use strict';
const fs = require('fs');
const { MiniTouch } = require('./minitouch.js');
const { TouchUI, MAP } = require('./mt_ui.js');

const VK = { W: '57', A: '41', S: '53', D: '44', F: '46', SPACE: '20', ENTER: '0D', ONE: '31', TWO: '32' };
const STICK_ID = 0, CAM_ID = 1, UI_ID = 2, FIST_ID = 3;   // 各占一个触点，互不打断
const PUSH = 90;              // 推杆像素（正常走）
const RUN_PUSH = Math.round(PUSH * 2);   // 前进方向推 2 倍距离（180px）→ 触发奔跑
const CAM_MAX = 300;          // 单次滑屏最大像素
const wait = ms => new Promise(r => setTimeout(r, ms));

class MtInput {
  constructor() {
    this.ui = null;
    this.mt = null;
    this.stick = null;        // 当前推杆方向 {dx,dy} 或 null
    this.stickDown = false;
    this._lock = Promise.resolve();
  }

  async start() {
    try {
      await require('./mt_boot.js').ensureMinitouch({ quiet: true });   // 自愈：minitouch 掉线/转发丢失自动重建
      this.ui = await new TouchUI().init();
      this.mt = this.ui.mt;
      return true;
    } catch (e) { console.log('  触摸输入初始化失败: ' + e.message); return false; }
  }
  stop() { try { this._releaseStick(); this.mt && this.mt.close(); } catch (e) { } this.mt = null; }
  async focus() { return 'OK(touch,无需焦点)'; }
  async refresh() { return true; }
  async sleep(ms) { return wait(ms); }

  // ---------- 摇杆 ----------
  _rawStick(dx, dy) {
    const a = this.ui.toScreen(MAP.gesture.joystick_anchor);
    const ra = this.ui.toRaw(a.x, a.y);
    const rb = this.ui.toRaw(a.x + dx, a.y + dy);
    return { a: ra, b: rb };
  }
  async _pushStick(dx, dy) {
    const { a, b } = this._rawStick(dx, dy);
    await this.mt._send(`d ${STICK_ID} ${a.x} ${a.y} 50\nc\n`);
    await wait(50);
    for (let i = 1; i <= 5; i++) {
      const x = Math.round(a.x + (b.x - a.x) * i / 5);
      const y = Math.round(a.y + (b.y - a.y) * i / 5);
      await this.mt._send(`m ${STICK_ID} ${x} ${y} 50\nc\n`);
      await wait(25);
    }
    this.stickDown = true;
    this.stick = { dx, dy };
  }
  async _releaseStick() {
    if (!this.stickDown || !this.mt) { this.stickDown = false; this.stick = null; return; }
    try { await this.mt._send(`u ${STICK_ID}\nc\n`); } catch (e) { }
    this.stickDown = false; this.stick = null;
  }

  // 单触点连续推杆：直接给屏幕方向角（0=正上，顺时针为正），
  // 全程按住不松手，只改触点坐标 —— 走路不会一顿一顿
  async setStickAngle(phiDeg, radius = PUSH) {
    if (!this.mt) return;
    // 死区：方向变化小于 4° 且已经按住时，什么都不发。
    // 反复重发同一条 m 指令会让游戏重置摇杆加速，导致走起来很慢。
    if (this.stickDown && this.stickAngle != null && Math.abs(((phiDeg - this.stickAngle + 540) % 360) - 180) < 8) return;
    this.stickAngle = phiDeg;
    // 前进方向（±45° 内）推得更远 → 奔跑；其余方向保持普通速度
    const fwd = Math.abs(((phiDeg + 540) % 360) - 180) <= 45;
    const runR = (radius === PUSH && fwd) ? RUN_PUSH : radius;
    const rad = phiDeg * Math.PI / 180;
    const dx = Math.sin(rad) * runR;
    const dy = -Math.cos(rad) * runR;
    const a = this.ui.toScreen(MAP.gesture.joystick_anchor);
    const ra = this.ui.toRaw(a.x, a.y);
    const rb = this.ui.toRaw(a.x + dx, a.y + dy);
    if (!this.stickDown) {
      await this.mt._send(`d ${STICK_ID} ${ra.x} ${ra.y} 50\nc\n`);
      this.stickDown = true;
      await wait(50);
    }
    await this.mt._send(`m ${STICK_ID} ${rb.x} ${rb.y} 50\nc\n`);
    this.stick = { dx, dy };
  }
  async stopStick() { await this._releaseStick(); }

  // ---------- 对外：按键（WASD → 摇杆，其它 → 屏幕点按）----------
  async kd(vk) {
    const v = String(vk).toUpperCase();
    const map = { '57': [0, -RUN_PUSH], '53': [0, PUSH], '41': [-PUSH, 0], '44': [PUSH, 0] };
    const dir = map[v];
    if (!dir) return;                       // 非移动键的 kd 在触摸下无效
    await this._pushStick(dir[0], dir[1]);
  }
  async ku(vk) {
    const v = String(vk).toUpperCase();
    if (!['57', '53', '41', '44'].includes(v)) return;
    await this._releaseStick();
  }
  async hold(vk, ms) { await this.kd(vk); await wait(ms); await this.ku(vk); }

  // ---------- 视角 ----------
  async move(dx, dy) {
    if (!this.mt) return;
    const cl = v => Math.max(-CAM_MAX, Math.min(CAM_MAX, Math.round(v)));
    const ddx = cl(dx), ddy = cl(dy);
    if (!ddx && !ddy) return;
    const c = this.ui.toScreen(MAP.gesture.camera_anchor);
    const a = this.ui.toRaw(c.x, c.y);
    const b = this.ui.toRaw(c.x + ddx, c.y + ddy);
    await this.mt._send(`d ${CAM_ID} ${a.x} ${a.y} 50\nc\n`);
    await wait(40);
    const N = 8;
    for (let i = 1; i <= N; i++) {
      const x = Math.round(a.x + (b.x - a.x) * i / N);
      const y = Math.round(a.y + (b.y - a.y) * i / N);
      await this.mt._send(`m ${CAM_ID} ${x} ${y} 50\nc\n`);
      await wait(28);
    }
    await this.mt._send(`u ${CAM_ID}\nc\n`);
    await wait(30);
  }

  // ---------- 采集 / 攻击 ----------
  async click() { await this.ui.tapNamed('harvest_fist', 90); }
  async ldown() {
    if (!this.mt) return;
    const p = this.ui.toScreen(MAP.button.harvest_fist);
    const r = this.ui.toRaw(p.x, p.y);
    await this.mt._send(`d ${FIST_ID} ${r.x} ${r.y} 50\nc\n`);   // 独立触点，不影响摇杆
    this.fistDown = true;
  }
  async lup() {
    if (!this.mt || !this.fistDown) { this.fistDown = false; return; }
    await this.mt._send(`u ${FIST_ID}\nc\n`);
    this.fistDown = false;
  }

  // ---------- 杂项 ----------
  async rightClick() { return true; }        // 触摸无光标，空实现
  async tap(vk) {
    const v = String(vk).toUpperCase();
    if (v === '46') { await this.ui.tapNamed('harvest_fist', 90); return; }      // F = 采集/攻击
    if (v === '31') { await this._heal('slot1_medkit'); return; }                // 1 = 回血（医疗箱 1 号格）
    if (v === '32') { await this._heal('slot2'); return; }                       // 2 = 医疗箱 2 号格
    if (v === '0D') {                                                           // Enter = 点屏幕中央（关对话框）
      await this.ui.tapScreen(Math.round(this.ui.W / 2), Math.round(this.ui.H / 2), 120);
      return;
    }
    if (v === '20') { await this.ui.tapNamed('jump', 90); return; }              // 空格 = 跳跃
  }

  // 按坐标表名字点击（给 revive.js 这类上层用）
  async tapNamed(name, holdMs = 120) {
    if (!this.ui) return;
    await this.ui.tapNamed(name, holdMs);
  }

  async _heal(slotName) {
    await this.ui.tapNamed('medical_box', 120);
    await wait(MAP.timing.box_open_wait_ms);
    await this.ui.tapNamed(slotName, MAP.timing.slot_tap_hold_ms);
    await wait(MAP.timing.heal_cast_ms);      // 读条 6 秒
  }
}

module.exports = { MtInput, VK };
