// 排队/插话文案（API2-Q16，ADR 0138）：n=1 与 n≥2 两套，zh/en 同步；合并子行来源徽标。
import test from 'node:test'
import assert from 'node:assert/strict'

test('queue and interject copy follows the merged-turn behaviour in both languages', async () => {
  globalThis.localStorage = { getItem: () => 'zh', setItem() {}, removeItem() {} }
  globalThis.document = { documentElement: {}, createElement: () => ({}) } // vue's runtime-dom touches a template at import
  const { t, setLang } = await import('../src/i18n.js')
  for (const [lang, checks] of Object.entries({
    zh: {
      placeholderBusy: /下一轮输入/,
      placeholderBusyMerged: /合并发给模型/,
      waitingTitle: /等当前这一轮结束（1 条）$/,
      waitingTitleMerged: /合并为一条发送/,
      waitingMergeHint: /合并为一条/,
      interjectHint: /合并块第一条/,
      panel: '人发', schedule: '定时任务', delivery: '程序回送',
    },
    en: {
      placeholderBusy: /next turn/,
      placeholderBusyMerged: /merged and sent to the model/,
      waitingTitle: /finish \(1\)$/,
      waitingTitleMerged: /sent as one message/,
      waitingMergeHint: /merged into one/,
      interjectHint: /first in the merged block/,
      panel: 'Sent', schedule: 'Scheduled', delivery: 'Program',
    },
  })) {
    setLang(lang)
    assert.match(t('chat.placeholderBusy'), checks.placeholderBusy)
    assert.match(t('chat.placeholderBusyMerged'), checks.placeholderBusyMerged)
    assert.match(t('chat.waitingTitle', { n: 1 }), checks.waitingTitle)
    assert.match(t('chat.waitingTitleMerged', { n: 2 }), checks.waitingTitleMerged)
    assert.match(t('chat.waitingMergeHint'), checks.waitingMergeHint)
    assert.match(t('chat.interjectHint'), checks.interjectHint)
    for (const k of ['panel', 'schedule', 'delivery']) assert.equal(t('mergedSource.' + k), checks[k])
  }
})
