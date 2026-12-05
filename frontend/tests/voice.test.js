// 文件说明：node --test 测语音输入（ADR 0060）的纯逻辑：长按空格判定、识别出的文字插回光标处、
// 降采样与 WAV 编码。不需要浏览器。
// 时间：2026-11-19
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { HOLD_MS, SpaceHold, downsample, encodeWav, fmtClock, insecureOriginGuide, insertAt, micUnavailable, rms } from '../src/voice.js'

/** 假的计时器：手动推进时间。 */
function fakeTimers() {
  let now = 0
  let seq = 0
  const pending = new Map()
  return {
    setTimeout(fn, ms) { pending.set(++seq, { fn, at: now + ms }); return seq },
    clearTimeout(id) { pending.delete(id) },
    advance(ms) {
      now += ms
      for (const [id, p] of [...pending]) {
        if (p.at <= now) { pending.delete(id); p.fn() }
      }
    },
  }
}

const key = (k, extra = {}) => ({ key: k, code: k === ' ' ? 'Space' : k, preventDefault() { this.prevented = true }, ...extra })

function setup() {
  const timers = fakeTimers()
  const calls = []
  const hold = new SpaceHold({ timers, onHold: (b) => calls.push(['hold', b]), onRelease: () => calls.push(['release']) })
  return { timers, calls, hold }
}

test('a short press of Space is just a space', () => {
  const { timers, calls, hold } = setup()
  const down = key(' ')
  assert.equal(hold.keydown(down, { value: 'ab', selectionStart: 2, selectionEnd: 2 }), false)
  assert.equal(down.prevented, undefined) // 照常插入空格
  timers.advance(HOLD_MS - 1)
  hold.keyup(key(' '))
  timers.advance(1000)
  assert.deepEqual(calls, [])
})

test('holding Space for 500 ms starts recording and releasing it stops', () => {
  const { timers, calls, hold } = setup()
  hold.keydown(key(' '), { value: 'ab', selectionStart: 1, selectionEnd: 2 })
  const repeat = key(' ', { repeat: true })
  assert.equal(hold.keydown(repeat), true) // 自动重复的空格吞掉
  assert.equal(repeat.prevented, true)
  timers.advance(HOLD_MS)
  assert.deepEqual(calls, [['hold', { value: 'ab', start: 1, end: 2 }]])
  assert.equal(hold.keydown(key(' ', { repeat: true })), true)
  assert.equal(hold.keyup(key(' ')), true)
  assert.deepEqual(calls.at(-1), ['release'])
  assert.equal(hold.keyup(key(' ')), false) // 第二次 keyup（页面和输入框各一次）不再触发
})

test('modifiers, the IME and a disabled state leave Space alone', () => {
  for (const extra of [{ ctrlKey: true }, { shiftKey: true }, { altKey: true }, { metaKey: true }, { isComposing: true }, { keyCode: 229 }]) {
    const { timers, calls, hold } = setup()
    hold.keydown(key(' ', extra), { value: '' })
    timers.advance(HOLD_MS * 2)
    assert.deepEqual(calls, [], JSON.stringify(extra))
  }
  const timers = fakeTimers()
  const calls = []
  const hold = new SpaceHold({ timers, enabled: () => false, onHold: () => calls.push('hold') })
  hold.keydown(key(' '), { value: '' })
  timers.advance(HOLD_MS * 2)
  assert.deepEqual(calls, [])
})

test('another key while waiting cancels the hold; blur stops a recording', () => {
  const { timers, calls, hold } = setup()
  hold.keydown(key(' '), { value: '' })
  hold.keydown(key('a'))
  timers.advance(HOLD_MS * 2)
  assert.deepEqual(calls, [])
  hold.keydown(key(' '), { value: '' })
  timers.advance(HOLD_MS)
  hold.blur()
  assert.deepEqual(calls.map((c) => c[0]), ['hold', 'release'])
})

test('after the automatic stop, a Space still held types nothing until it is released', () => {
  const { timers, calls, hold } = setup()
  hold.keydown(key(' '), { value: '' })
  timers.advance(HOLD_MS)
  hold.forceRelease()
  assert.deepEqual(calls.map((c) => c[0]), ['hold', 'release'])
  const repeat = key(' ', { repeat: true })
  assert.equal(hold.keydown(repeat), true)
  assert.equal(repeat.prevented, true)
  assert.equal(hold.keyup(key(' ')), true)
  assert.equal(calls.length, 2) // 松开不会再触发一次结束
  const next = key(' ')
  assert.equal(hold.keydown(next, { value: '' }), false) // 之后的空格恢复正常
  assert.equal(next.prevented, undefined)
})

test('recognized text goes where the caret was, replacing a selection', () => {
  assert.deepEqual(insertAt('前后', 1, 1, '中'), { value: '前中后', caret: 2 })
  assert.deepEqual(insertAt('abcdef', 2, 4, 'X'), { value: 'abXef', caret: 3 })
  assert.deepEqual(insertAt('ab', 99, 99, 'c'), { value: 'abc', caret: 3 })
  assert.deepEqual(insertAt('', 0, 0, '你好'), { value: '你好', caret: 2 })
})

test('48 kHz is averaged down to 16 kHz', () => {
  const input = Float32Array.from({ length: 48 }, (_, i) => (i % 3 === 0 ? 0.3 : 0))
  const out = downsample(input, 48000, 16000)
  assert.equal(out.length, 16)
  assert.ok(Math.abs(out[0] - 0.1) < 1e-6)
  assert.equal(downsample(Float32Array.from([0.5]), 16000, 16000)[0], 0.5)
  assert.equal(downsample(new Float32Array(0), 48000).length, 0)
})

test('the WAV is 16 kHz mono 16-bit PCM with a 44-byte header', () => {
  const buf = encodeWav(Float32Array.from([0, 1, -1, 2]), 16000)
  const v = new DataView(buf)
  const text = (o, n) => String.fromCharCode(...new Uint8Array(buf, o, n))
  assert.equal(buf.byteLength, 44 + 8)
  assert.equal(text(0, 4), 'RIFF')
  assert.equal(text(8, 4), 'WAVE')
  assert.equal(v.getUint16(20, true), 1) // PCM
  assert.equal(v.getUint16(22, true), 1) // 单声道
  assert.equal(v.getUint32(24, true), 16000)
  assert.equal(v.getUint16(34, true), 16)
  assert.equal(v.getUint32(40, true), 8)
  assert.deepEqual([0, 1, 2, 3].map((i) => v.getInt16(44 + i * 2, true)), [0, 32767, -32768, 32767]) // 超出的截到边界
})

test('the level and the clock', () => {
  assert.equal(fmtClock(7.9), '0:07')
  assert.equal(fmtClock(30), '0:30')
  assert.equal(rms(Float32Array.from([0.5, -0.5])), 0.5)
})

test('the microphone is usable only in a secure context with getUserMedia', () => {
  const mic = { mediaDevices: { getUserMedia() {} } }
  assert.equal(micUnavailable({ isSecureContext: true, navigator: mic }), '')
  // 局域网 http：Chrome 在不安全的页面里连 mediaDevices 都不给
  assert.equal(micUnavailable({ isSecureContext: false, navigator: {} }), 'insecure')
  // 浏览器开关把这个地址设为可信、重启后：安全上下文，接口也有了
  assert.equal(micUnavailable({ isSecureContext: true, navigator: mic }), '')
  assert.equal(micUnavailable({ isSecureContext: true, navigator: {} }), 'unsupported')
  assert.equal(micUnavailable({}), 'unsupported')
})

test('the guide points Edge to edge://flags and other Chromium browsers to chrome://flags', () => {
  const origin = 'http://192.168.1.5:8731'
  const chrome = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
  const edge = chrome + ' Edg/131.0.0.0'
  const edgeAndroid = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 EdgA/131.0.0.0'
  assert.deepEqual(insecureOriginGuide(chrome, origin),
    { flag: 'chrome://flags/#unsafely-treat-insecure-origin-as-secure', origin })
  assert.equal(insecureOriginGuide(edge, origin).flag, 'edge://flags/#unsafely-treat-insecure-origin-as-secure')
  assert.equal(insecureOriginGuide(edgeAndroid, origin).flag, 'edge://flags/#unsafely-treat-insecure-origin-as-secure')
})

test('browsers without the setting get no guide', () => {
  const origin = 'http://192.168.1.5:8731'
  const firefox = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0'
  const safari = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'
  const chromeIos = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1'
  for (const ua of [firefox, safari, chromeIos, '', undefined]) assert.equal(insecureOriginGuide(ua, origin), null)
})
