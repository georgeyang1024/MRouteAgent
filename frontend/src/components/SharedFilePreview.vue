<script setup>
// 共享文件预览层（票 11，§6.3）：点回复里的共享文件链接（或上传胶囊）弹出。
// 头部：文件名 + 相对目录 + 大小 +「新标签页打开 / 下载 / 复制链接 / 关闭」；
// 主体按类型分支：图片 <img>、音视频、HTML/Markdown/文本走服务端包装页 + 沙箱
// iframe（不放 allow-same-origin）、PDF 不内嵌给按钮与说明、其它给下载。
// 打开时先 HEAD 预检：404 给「文件不存在」并把新标签页/下载置灰。
// 不点遮罩关闭（ADR 0136）：只有显式按钮和 Esc；Esc 在捕获阶段监听，关闭后焦点
// 回到触发链接（触发方负责）。
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import {
  baseName, copyBase, dirName, fmtBytes, iframeKinds, previewKind, sharedUrl,
} from '../sharedRefs'
import UiIcon from './UiIcon.vue'

const props = defineProps({
  shareId: { type: String, required: true },
  path: { type: String, required: true },
  size: { type: Number, default: 0 }, // 字节；能拿到时显示
  publicUrl: { type: String, default: '' }, // 系统配置里的对外地址，复制链接用
})
const emit = defineEmits(['close'])

const kind = computed(() => previewKind(props.path))
const name = computed(() => baseName(props.path))
const dir = computed(() => dirName(props.path))
const previewUrl = computed(() => sharedUrl(props.shareId, props.path))
const downloadUrl = computed(() => previewUrl.value + '?download=1')
// 复制链接的主机：public_url 非空用它，否则当前地址
const fullLink = computed(() => sharedUrl(props.shareId, props.path, copyBase(props.publicUrl, location.origin)))

const head = ref('loading') // loading | ok | missing
let alive = true

onMounted(async () => {
  try {
    const res = await fetch(previewUrl.value, { method: 'HEAD' })
    if (!alive) return
    head.value = res.ok ? 'ok' : 'missing'
  } catch (e) {
    if (!alive) return
    head.value = 'missing' // 网络失败按同一状态显示，原因放 title
    missingWhy.value = String(e?.message || e || 'network error')
  }
})
onBeforeUnmount(() => { alive = false })

const missingWhy = ref('')

// Esc 关闭（捕获阶段，弹窗存活期间监听）
function onKey(e) {
  if (e.key === 'Escape') {
    e.stopPropagation()
    close()
  }
}
onMounted(() => {
  document.addEventListener('keydown', onKey, true)
  closeBtn.value?.focus() // 打开时焦点入弹窗（§6.3），关闭后由触发方回位
})
onBeforeUnmount(() => document.removeEventListener('keydown', onKey, true))
const closeBtn = ref(null)
function close() {
  emit('close')
}

// 复制链接：成功后 2s 显示「已复制」
const copied = ref(false)
async function copyLink() {
  if (await copyText(fullLink.value)) {
    copied.value = true
    setTimeout(() => { copied.value = false }, 2000)
  }
}

const useIframe = computed(() => head.value === 'ok' && iframeKinds().includes(kind.value))
</script>

<template>
  <div class="modal-mask fit">
    <div class="modal sf-preview-modal" role="dialog" aria-modal="true" :aria-label="t('shared.previewAria')">
      <div class="sf-head">
        <span class="sf-head-ico">
          <UiIcon :name="kind === 'image' ? 'image' : 'file-text'" :size="16" />
        </span>
        <span class="sf-head-name ellipsis" :title="path">{{ name }}</span>
        <span v-if="dir" class="sf-head-dir mono small muted ellipsis">{{ dir }}</span>
        <span v-if="size" class="sf-head-size small muted">{{ fmtBytes(size) }}</span>
        <span class="spacer"></span>
        <a class="ghost small sf-btn" :class="{ disabled: head !== 'ok' }" :href="head === 'ok' ? previewUrl : undefined"
           target="_blank" rel="noopener" :aria-disabled="head !== 'ok'">{{ t('shared.newTab') }}</a>
        <a class="ghost small sf-btn" :class="{ disabled: head !== 'ok' }" :href="head === 'ok' ? downloadUrl : undefined"
           :aria-disabled="head !== 'ok'">{{ t('shared.download') }}</a>
        <button type="button" class="ghost small sf-btn" @click="copyLink">
          {{ copied ? t('common.copied') : t('shared.copyLink') }}
        </button>
        <button type="button" ref="closeBtn" class="ghost small sf-btn" @click="close">{{ t('common.close') }}</button>
      </div>
      <div class="sf-body">
        <template v-if="head === 'loading'">
          <div class="sf-empty"><span class="history-loading"><UiIcon name="loader" :size="16" /> {{ t('common.loading') }}</span></div>
        </template>
        <template v-else-if="head === 'missing'">
          <div class="sf-empty" :title="missingWhy">
            <UiIcon name="alert" :size="28" />
            <div class="sf-empty-title">{{ t('shared.missing') }}</div>
            <p class="hint">{{ t('shared.missingHint') }}</p>
          </div>
        </template>
        <template v-else>
          <!-- HTML / Markdown / 文本：走服务端包装页；沙箱不放 allow-same-origin -->
          <iframe v-if="useIframe" class="sf-frame" :src="previewUrl"
                  sandbox="allow-scripts allow-forms allow-popups allow-downloads" title="preview"></iframe>
          <!-- 图片（含 SVG）：<img>，不内嵌 iframe -->
          <img v-else-if="kind === 'image'" class="sf-img" :src="previewUrl" :alt="name"
               @error="head = 'missing'" />
          <audio v-else-if="kind === 'audio'" class="sf-media" controls :src="previewUrl" @error="head = 'missing'"></audio>
          <video v-else-if="kind === 'video'" class="sf-media video" controls :src="previewUrl" @error="head = 'missing'"></video>
          <!-- PDF：不内嵌（响应带 CSP sandbox，Chrome/Edge 很可能不显示），给按钮与说明 -->
          <div v-else-if="kind === 'pdf'" class="sf-empty">
            <UiIcon name="file-text" :size="28" />
            <div class="sf-empty-title">{{ t('shared.pdfTitle') }}</div>
            <p class="hint">{{ t('shared.pdfHint') }}</p>
            <div class="row" style="gap: 8px">
              <a class="sf-primary" :href="previewUrl" target="_blank" rel="noopener">{{ t('shared.newTab') }}</a>
              <a class="ghost" :href="downloadUrl">{{ t('shared.download') }}</a>
            </div>
          </div>
          <!-- 其它类型（zip/docx/二进制/无扩展名）：给下载 -->
          <div v-else class="sf-empty">
            <UiIcon name="file-text" :size="28" />
            <div class="sf-empty-title">{{ t('shared.unsupported') }}</div>
            <div class="row" style="gap: 8px">
              <a class="sf-primary" :href="downloadUrl">{{ t('shared.download') }}</a>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
