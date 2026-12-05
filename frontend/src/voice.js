// 文件说明：面板的语音输入（ADR 0060）。上半部分是纯函数和不碰 DOM 的长按判定，
// node --test 能直接测；下半部分的录音器只在浏览器里运行，import 时不触碰任何浏览器对象。
// 时间：2026-11-19

/** 长按空格多久开始录音（毫秒）。 */
export const HOLD_MS = 500
/** 一段录音的上限（秒），到点自动停止；SenseVoice 单段 30 秒内最稳。 */
export const MAX_SECONDS = 30
/** 不到这么长（秒）的录音当误触丢弃。 */
export const MIN_SECONDS = 0.3
/** 交给识别的录音的采样率。 */
export const RATE = 16000

/** 秒数显示成 m:ss。 */
export function fmtClock(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** 把一段识别出的文字插到输入框原来的光标处（有选中时替换选中），返回新文字和插入后光标的位置。 */
export function insertAt(value, start, end, text) {
  const v = String(value || '')
  const s = Math.max(0, Math.min(v.length, Number(start) || 0))
  const e = Math.max(s, Math.min(v.length, Number(end ?? s) || s))
  const piece = String(text || '')
  return { value: v.slice(0, s) + piece + v.slice(e), caret: s + piece.length }
}

/** 把任意采样率的单声道浮点采样降到 `outRate`：每个输出采样取对应区间的平均值，
 *  兼作简单的低通，避免直接抽点带来的混叠。输入采样率不高于输出时原样返回副本。 */
export function downsample(input, inRate, outRate = RATE) {
  if (!input || !input.length) return new Float32Array(0)
  if (inRate <= outRate) return Float32Array.from(input)
  const ratio = inRate / outRate
  const length = Math.floor(input.length / ratio)
  const out = new Float32Array(length)
  for (let i = 0; i < length; i++) {
    const from = Math.floor(i * ratio)
    const to = Math.min(input.length, Math.floor((i + 1) * ratio))
    let sum = 0
    for (let j = from; j < to; j++) sum += input[j]
    out[i] = to > from ? sum / (to - from) : input[from]
  }
  return out
}

/** 浮点采样编码成 16bit PCM 单声道 WAV（RIFF 头 44 字节），返回 ArrayBuffer。 */
export function encodeWav(samples, rate = RATE) {
  const n = samples.length
  const buffer = new ArrayBuffer(44 + n * 2)
  const view = new DataView(buffer)
  const ascii = (offset, text) => { for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i)) }
  ascii(0, 'RIFF')
  view.setUint32(4, 36 + n * 2, true)
  ascii(8, 'WAVE')
  ascii(12, 'fmt ')
  view.setUint32(16, 16, true) // fmt chunk 长度
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // 单声道
  view.setUint32(24, rate, true)
  view.setUint32(28, rate * 2, true) // 每秒字节数
  view.setUint16(32, 2, true) // 每帧字节数
  view.setUint16(34, 16, true) // 位深
  ascii(36, 'data')
  view.setUint32(40, n * 2, true)
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]))
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true)
  }
  return buffer
}

/** 一段浮点采样的音量（均方根，0 到 1），给语音框的音量条用。 */
export function rms(samples) {
  if (!samples || !samples.length) return 0
  let sum = 0
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i]
  return Math.sqrt(sum / samples.length)
}

/** 长按空格的判定，不碰 DOM：输入框的 keydown/keyup 交给它，它决定吞不吞这个键、
 *  什么时候开始和结束录音。规则（ADR 0060）：
 *  - 只有不带修饰键、输入法不在选字时的空格才算；
 *  - 按下时照常插入空格（不拦），记下按下前的文字和选区，开始计时；
 *  - 按住期间系统自动重复的空格一律吞掉；
 *  - 不到 HOLD_MS 松开：就是一个普通空格；
 *  - 按满 HOLD_MS：调用 onHold(按下前的状态)，由调用方撤掉那个空格并开始录音；
 *  - 录音中松开空格：调用 onRelease()；
 *  - 计时期间按了别的键：放弃这次长按，照常打字。
 *  `enabled()` 为假时完全不介入。`timers` 可以替换成假的计时器，方便测试。 */
export class SpaceHold {
  constructor({ onHold, onRelease, enabled = () => true, holdMs = HOLD_MS, timers = globalThis } = {}) {
    this.onHold = onHold
    this.onRelease = onRelease
    this.enabled = enabled
    this.holdMs = holdMs
    this.timers = timers
    this.timer = null // 计时中
    this.holding = false // 已按满，正在录音（或准备录音）
    this.swallow = false // 到点自动停止后空格还按着：松开之前的自动重复照样吞掉
    this.before = null // 按下前输入框的 { value, start, end }
  }

  /** 输入框的 keydown；返回 true 表示这个键由长按处理（调用方不再按 Enter 等处理它）。 */
  keydown(e, field) {
    const space = e.key === ' ' || e.code === 'Space'
    if (!space) {
      if (this.timer) this.cancel() // 计时中按了别的键：照常打字
      return false
    }
    if (this.holding || this.timer || this.swallow) {
      e.preventDefault() // 按住期间的自动重复，吞掉
      return true
    }
    if (e.repeat || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || e.isComposing || e.keyCode === 229) return false
    if (!this.enabled()) return false
    this.before = { value: field?.value ?? '', start: field?.selectionStart ?? 0, end: field?.selectionEnd ?? 0 }
    this.timer = this.timers.setTimeout(() => {
      this.timer = null
      this.holding = true
      this.onHold?.(this.before)
    }, this.holdMs)
    return false // 不拦：这一下照常插入空格
  }

  /** 空格松开（输入框或整个页面的 keyup 都可以交过来）。 */
  keyup(e) {
    if (!(e.key === ' ' || e.code === 'Space')) return false
    if (this.timer) {
      this.cancel()
      return false
    }
    if (this.holding) {
      this.holding = false
      this.onRelease?.()
      return true
    }
    if (this.swallow) {
      this.swallow = false
      return true
    }
    return false
  }

  /** 录音到点自动停止：等同松开，但空格还按着，直到真正松开前的自动重复都吞掉。 */
  forceRelease() {
    if (!this.holding) return
    this.holding = false
    this.swallow = true
    this.onRelease?.()
  }

  /** 窗口失去焦点：录音中等同松开，计时中放弃。 */
  blur() {
    this.swallow = false // 失焦后收不到这次的 keyup，不能一直吞下去
    if (this.timer) this.cancel()
    else if (this.holding) {
      this.holding = false
      this.onRelease?.()
    }
  }

  cancel() {
    if (this.timer) this.timers.clearTimeout(this.timer)
    this.timer = null
  }
}

/** 这个页面能不能用麦克风：浏览器只在安全上下文（HTTPS、localhost、127.0.0.1，或在浏览器开关里
 *  设为可信的地址）里给。返回 '' 表示能用，否则是原因的 key：'insecure' 或 'unsupported'。
 *  页面加载时判一次就够：开关要重启浏览器才生效，重启后页面会重新加载（ADR 0060）。
 *  `env` 默认是浏览器的全局对象，测试时换成假的。 */
export function micUnavailable(env = globalThis) {
  if (!env?.navigator) return 'unsupported'
  if (!env.isSecureContext) return 'insecure'
  if (!env.navigator.mediaDevices?.getUserMedia) return 'unsupported'
  return ''
}

/** 局域网 http 打开面板时，把这个地址设为可信的浏览器开关（ADR 0060）。
 *  Chromium 系浏览器返回 { flag, origin }：flag 是开关页的地址（网页打不开，只能复制给人粘到
 *  地址栏），origin 是要填进开关的面板地址；Firefox、Safari 等没有可用开关的返回 null。
 *  只看 UA 字符串：navigator.userAgentData 只在安全上下文里有，这里正是不安全的时候。 */
export function insecureOriginGuide(userAgent, origin) {
  const ua = String(userAgent || '')
  // iOS 上的 Chrome、Edge 是 WebKit 内核（CriOS/、EdgiOS/），UA 里没有 Chrome/，自然排除
  if (!/(Chrome|Chromium)\//.test(ua) || /Firefox\//.test(ua)) return null
  const scheme = /Edg(A)?\//.test(ua) ? 'edge' : 'chrome'
  return { flag: `${scheme}://flags/#unsafely-treat-insecure-origin-as-secure`, origin: String(origin || '') }
}

// -- 只在浏览器里运行 ------------------------------------------------------------

/** 一次录音：打开麦克风，收集浮点采样，停止时降到 16kHz 并编码成 WAV。
 *  用 ScriptProcessorNode 取采样：它已被标为过时，但各浏览器和 WebView2 都支持，
 *  AudioWorklet 要单独的模块文件，这里没必要。 */
export class Recorder {
  constructor({ onLevel } = {}) {
    this.onLevel = onLevel
    this.chunks = []
    this.length = 0
    this.stream = null
    this.ctx = null
    this.node = null
    this.source = null
    this.rate = RATE
    this.startedAt = 0
  }

  /** 打开麦克风开始录。拒绝权限或没有设备时抛出浏览器的错误（name 为 NotAllowedError 等）。 */
  async start() {
    // 降噪、回声消除、自动增益是给说话准备的，正合识别的需要（ADR 0060）
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    const Ctx = window.AudioContext || window.webkitAudioContext
    this.ctx = new Ctx()
    // 不是在按键的同一时刻建的，个别浏览器会让它处于挂起状态
    if (this.ctx.state === 'suspended') await this.ctx.resume().catch(() => {})
    this.rate = this.ctx.sampleRate
    this.source = this.ctx.createMediaStreamSource(this.stream)
    this.node = this.ctx.createScriptProcessor(4096, 1, 1)
    this.node.onaudioprocess = (ev) => {
      const data = ev.inputBuffer.getChannelData(0)
      this.chunks.push(new Float32Array(data))
      this.length += data.length
      this.onLevel?.(Math.min(1, rms(data) * 4))
    }
    this.source.connect(this.node)
    this.node.connect(this.ctx.destination) // 不接到输出上，部分浏览器不触发 onaudioprocess
    this.startedAt = performance.now()
  }

  /** 已经录了多少秒。 */
  seconds() {
    return this.rate ? this.length / this.rate : 0
  }

  /** 停止并交出 { wav: Blob, seconds }；最多保留 MAX_SECONDS 秒。 */
  stop() {
    this.close()
    const all = new Float32Array(this.length)
    let offset = 0
    for (const c of this.chunks) {
      all.set(c, offset)
      offset += c.length
    }
    const capped = all.subarray(0, Math.min(all.length, Math.floor(MAX_SECONDS * this.rate)))
    const samples = downsample(capped, this.rate, RATE)
    return { wav: new Blob([encodeWav(samples, RATE)], { type: 'audio/wav' }), seconds: samples.length / RATE }
  }

  /** 关掉麦克风和音频处理，不交出录音。 */
  close() {
    try { this.node && (this.node.onaudioprocess = null) } catch {}
    try { this.source?.disconnect() } catch {}
    try { this.node?.disconnect() } catch {}
    try { this.stream?.getTracks().forEach((tr) => tr.stop()) } catch {}
    try { this.ctx?.close() } catch {}
    this.stream = null
    this.ctx = null
    this.node = null
    this.source = null
  }
}
