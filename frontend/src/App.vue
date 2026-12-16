<template>
  <div class="app-layout" v-if="!loading">
    <SentimentBar
      :data="sentiment"
      :active-sector="activeSector"
      :active-view="activeView"
      :signal-count="signalItems.length"
      :buy-ok-count="buyOkCount"
      @sector-click="onSectorClick"
      @view-change="onViewChange"
      @open-subscribe="openSubscribeModal"
    />

    <TrackingPanel
      v-if="activeView === 'tracking'"
      @inspect-symbol="onInspectSymbol"
      @buy-ok-change="buyOkCount = $event"
    />

    <div v-else class="main-content" :class="{ 'mobile-detail-open': mobileShowDetail }">
      <div class="left-panel">
        <StockList
          :items="signalItems"
          :selected-index="selectedIdx"
          :active-tag="activeTag"
          :tag-counts="tagCounts"
          :favorites-only="favoritesOnly"
          :favorites-count="favoritesCount"
          @select="onSelectStock"
          @tag-change="onTagChange"
          @toggle-favorites-only="favoritesOnly = !favoritesOnly; loadSignals()"
        />
      </div>
      <div class="right-panel">
        <div class="mobile-back-bar" @click="mobileShowDetail = false">
          <span class="back-arrow">← 返回选股列表</span>
          <span class="back-sym" v-if="klineData?.stock">
            {{ klineData.stock.name }} ({{ klineData.stock.symbol }})
          </span>
        </div>
        <KlineChart
          :stock="klineData?.stock"
          :bars="klineData?.bars || []"
          :signal-markers="klineData?.signal_markers || []"
          :fsm="klineData?.fsm || null"
          :struct-stop="currentStructStop"
          :take-profit="currentTakeProfit"
          @toggle-favorite="onToggleFavorite"
        />
        <JournalPanel
          :symbol="currentSymbol"
          :journals="klineData?.journals || []"
          :regime="sentiment?.regime || 'NEUTRAL'"
          :last-close="klineData?.bars?.length ? klineData.bars[klineData.bars.length - 1].close : null"
          :struct-stop="currentStructStop"
          :take-profit="currentTakeProfit"
          :is-low-liq="(signalItems[selectedIdx]?.tags || []).includes('LOW_LIQ')"
          @saved="loadKline(currentSymbol)"
        />
      </div>
    </div>

    <!-- WeChat WxPusher Subscription Modal -->
    <div v-if="showSubModal" class="sub-modal-mask" @click.self="showSubModal = false">
      <div class="sub-modal">
        <div class="sm-head">
          <h3>🔔 微信扫码订阅每日推送</h3>
          <button class="sm-close" @click="showSubModal = false">✕</button>
        </div>
        <p class="sm-desc">无需装 App、安卓/苹果全机型微信直达，扫码关注即可自动接收：</p>
        <ul class="sm-sched">
          <li v-for="s in (pushInfo?.schedules || [])" :key="s.time">
            <span class="sm-time">{{ s.time }}</span>
            <span>{{ s.label }}</span>
          </li>
        </ul>
        <div class="sm-qr-box">
          <template v-if="pushInfo?.wxpusher_enabled && pushInfo?.qr_url">
            <img :src="pushInfo.qr_url" alt="微信订阅二维码" class="sm-qr-img" />
            <p class="sm-qr-tip">微信扫一扫（手机端长按识别）关注即自动订阅</p>
            <p class="sm-sub-cnt" v-if="pushInfo.subscriber_count != null">当前已有 <strong>{{ pushInfo.subscriber_count }}</strong> 位订阅者</p>
            <a
              v-if="pushInfo.subscribe_link"
              :href="pushInfo.subscribe_link"
              target="_blank"
              rel="noopener"
              class="sm-link-btn"
            >🔗 或点此打开订阅页面</a>
          </template>
          <template v-else-if="pushInfo?.wxpusher_enabled">
            <p class="sm-ok-tip">✅ 微信推送频道已启用。</p>
            <a
              v-if="pushInfo.subscribe_link"
              :href="pushInfo.subscribe_link"
              target="_blank"
              rel="noopener"
              class="sm-link-btn"
            >🔗 点击前往微信订阅</a>
          </template>
          <template v-else>
            <p class="sm-wait-tip">⏳ 微信推送频道配置中，即将开放订阅。</p>
          </template>
        </div>
      </div>
    </div>

    <!-- Mobile Fixed Bottom Navigation Bar -->
    <nav class="mobile-bottom-nav">
      <button
        class="m-nav-btn"
        :class="{ active: activeView === 'screening' }"
        @click="onViewChange('screening')"
      >
        <span class="m-nav-ico">📋</span>
        <span class="m-nav-lbl">今日选股 <small v-if="signalItems.length">({{ signalItems.length }})</small></span>
      </button>
      <button
        class="m-nav-btn"
        :class="{ active: activeView === 'tracking' }"
        @click="onViewChange('tracking')"
      >
        <span class="m-nav-ico">🎯</span>
        <span class="m-nav-lbl">
          验证追踪
          <span v-if="buyOkCount > 0" class="m-buy-badge">{{ buyOkCount }}买点</span>
        </span>
      </button>
    </nav>
  </div>

  <div v-else class="loading-screen">
    <div class="spinner"></div>
    <p>正在加载 AI选股器...</p>
    <p class="loading-hint" v-if="needSeed">正在初始化演示数据，首次约需 5~10 秒...</p>
  </div>
</template>

<script setup>
import { ref, onMounted, computed, watch } from 'vue'
import SentimentBar from './components/SentimentBar.vue'
import StockList from './components/StockList.vue'
import KlineChart from './components/KlineChart.vue'
import JournalPanel from './components/JournalPanel.vue'
import TrackingPanel from './components/TrackingPanel.vue'
import { useKeyboard } from './composables/useKeyboard.js'
import {
  getSentimentLatest, getSignals, getKline, toggleFavorite,
  getSystemStatus, triggerSeedDemo, getTrackingOverview, getPushInfo,
} from './api.js'

const loading = ref(true)
const needSeed = ref(false)
const activeView = ref('screening')
const mobileShowDetail = ref(false)
const showSubModal = ref(false)
const pushInfo = ref(null)
const sentiment = ref(null)
const signalItems = ref([])
const tagCounts = ref({})
const favoritesCount = ref(0)
const buyOkCount = ref(0)
const selectedIdx = ref(0)
const activeTag = ref('ALL')
const activeSector = ref(null)
const favoritesOnly = ref(false)
const klineData = ref(null)

const currentSymbol = computed(() => {
  const item = signalItems.value[selectedIdx.value]
  return klineData.value?.stock?.symbol || item?.symbol || ''
})

const currentStructStop = computed(() => {
  const item = signalItems.value[selectedIdx.value]
  if (item && item.symbol === klineData.value?.stock?.symbol && item.struct_stop != null) {
    return item.struct_stop
  }
  const markers = klineData.value?.signal_markers || []
  if (markers.length) {
    const last = markers[markers.length - 1]
    if (last.struct_stop != null) return last.struct_stop
  }
  return item?.struct_stop || null
})

const currentTakeProfit = computed(() => {
  const item = signalItems.value[selectedIdx.value]
  if (item && item.symbol === klineData.value?.stock?.symbol && item.take_profit != null) {
    return item.take_profit
  }
  const markers = klineData.value?.signal_markers || []
  if (markers.length) {
    const last = markers[markers.length - 1]
    if (last.take_profit != null) return last.take_profit
  }
  return item?.take_profit || null
})

async function loadSentiment() {
  try {
    const { data } = await getSentimentLatest()
    sentiment.value = data
  } catch { /* initial load may fail before seed */ }
}

async function loadBuyOkBadge() {
  try {
    const { data } = await getTrackingOverview({ days: 2 })
    buyOkCount.value = data?.latest_validation?.counts?.BUY_OK || 0
  } catch { /* non-blocking */ }
}

async function loadSignals() {
  try {
    const { data } = await getSignals({
      tag: activeTag.value,
      sector: activeSector.value,
      favoritesOnly: favoritesOnly.value,
    })
    signalItems.value = data.items || []
    tagCounts.value = data.tag_counts || {}
    favoritesCount.value = data.favorites_count || 0
    if (selectedIdx.value >= signalItems.value.length) {
      selectedIdx.value = Math.max(0, signalItems.value.length - 1)
    }
  } catch { signalItems.value = [] }
}

async function loadKline(symbol) {
  if (!symbol) { klineData.value = null; return }
  try {
    const { data } = await getKline(symbol)
    klineData.value = data
  } catch { klineData.value = null }
}

function onViewChange(view) {
  activeView.value = view
  if (view === 'screening') {
    mobileShowDetail.value = false
  }
}

async function openSubscribeModal() {
  showSubModal.value = true
  try {
    const { data } = await getPushInfo()
    pushInfo.value = data
  } catch { /* ignore */ }
}

function onSelectStock(idx) {
  selectedIdx.value = idx
  mobileShowDetail.value = true
}

async function onInspectSymbol(symbol) {
  activeView.value = 'screening'
  mobileShowDetail.value = true
  const idx = signalItems.value.findIndex((x) => x.symbol === symbol)
  if (idx >= 0) {
    selectedIdx.value = idx
    await loadKline(symbol)
  } else {
    await loadKline(symbol)
  }
}

function onTagChange(tag) {
  activeTag.value = tag
  selectedIdx.value = 0
  loadSignals()
}

function onSectorClick(sector) {
  activeSector.value = sector
  selectedIdx.value = 0
  loadSignals()
}

async function onToggleFavorite() {
  const sym = currentSymbol.value
  if (!sym) return
  try {
    const { data } = await toggleFavorite(sym)
    const item = signalItems.value.find((x) => x.symbol === sym)
    if (item) item.is_favorited = data.is_favorited
    favoritesCount.value = data.favorites_count
    if (klineData.value?.stock) {
      klineData.value.stock.is_favorited = data.is_favorited
    }
    if (favoritesOnly.value && !data.is_favorited) {
      await loadSignals()
    }
  } catch (e) {
    console.error('Toggle favorite failed:', e)
  }
}

watch(selectedIdx, (idx) => {
  const item = signalItems.value[idx]
  if (item) loadKline(item.symbol)
})

watch(signalItems, (items) => {
  if (items.length > 0 && selectedIdx.value === 0 && !klineData.value) {
    loadKline(items[0].symbol)
  }
})

useKeyboard({
  onPrev: () => { if (selectedIdx.value > 0) selectedIdx.value-- },
  onNext: () => { if (selectedIdx.value < signalItems.value.length - 1) selectedIdx.value++ },
  onTagSwitch: (tag) => onTagChange(tag),
  onToggleFavorite: () => onToggleFavorite(),
})

onMounted(async () => {
  try {
    const { data: status } = await getSystemStatus()
    if (!status.bar_count || status.bar_count === 0) {
      needSeed.value = true
      await triggerSeedDemo()
    }
  } catch {
    needSeed.value = true
    try { await triggerSeedDemo() } catch { /* ok */ }
  }
  await Promise.all([loadSentiment(), loadSignals(), loadBuyOkBadge()])
  loading.value = false
})
</script>

<style>
*, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }
html, body {
  font-family: -apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
  background: #090d16;
  color: #e2e8f0;
  overflow: hidden;
  -webkit-font-smoothing: antialiased;
}

::-webkit-scrollbar { width: 6px; height: 6px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: #263248; border-radius: 3px; }

.app-layout {
  display: flex;
  flex-direction: column;
  height: 100vh;
  height: 100dvh;
  width: 100vw;
  overflow: hidden;
}

.main-content {
  display: flex;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.left-panel {
  width: 28%;
  min-width: 290px;
  max-width: 390px;
  flex-shrink: 0;
  min-height: 0;
}

.right-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  background: #0b101d;
}

.mobile-back-bar {
  display: none;
}

.mobile-bottom-nav {
  display: none;
}

.sub-modal-mask {
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(2, 6, 23, 0.72);
  backdrop-filter: blur(6px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.sub-modal {
  width: 100%;
  max-width: 390px;
  background: #111827;
  border: 1px solid rgba(148, 163, 184, 0.22);
  border-radius: 14px;
  padding: 18px 20px;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.55);
}
.sm-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.sm-head h3 { font-size: 16px; color: #f8fafc; }
.sm-close {
  background: transparent;
  border: none;
  color: #94a3b8;
  font-size: 16px;
  cursor: pointer;
}
.sm-desc { font-size: 12px; color: #94a3b8; margin-bottom: 10px; }
.sm-sched {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 14px;
}
.sm-sched li {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #cbd5e1;
  background: rgba(30, 41, 59, 0.55);
  padding: 6px 9px;
  border-radius: 6px;
}
.sm-time {
  font-weight: 800;
  color: #38bdf8;
  font-variant-numeric: tabular-nums;
}
.sm-qr-box {
  background: #0b101d;
  border: 1px dashed rgba(148, 163, 184, 0.25);
  border-radius: 10px;
  padding: 16px;
  text-align: center;
}
.sm-qr-img {
  width: 196px;
  height: 196px;
  border-radius: 8px;
  background: #fff;
  padding: 6px;
}
.sm-qr-tip { margin-top: 8px; font-size: 12px; color: #6ee7b7; font-weight: 600; }
.sm-sub-cnt { margin-top: 4px; font-size: 11px; color: #94a3b8; }
.sm-link-btn {
  display: inline-block;
  margin-top: 10px;
  padding: 6px 14px;
  border-radius: 7px;
  background: rgba(34, 197, 94, 0.18);
  border: 1px solid rgba(74, 222, 128, 0.5);
  color: #bbf7d0;
  font-size: 12px;
  font-weight: 700;
  text-decoration: none;
}
.sm-link-btn:hover { background: rgba(34, 197, 94, 0.3); color: #fff; }
.sm-ok-tip { font-size: 12px; color: #6ee7b7; }
.sm-wait-tip { font-size: 12px; color: #fbbf24; line-height: 1.5; }

.loading-screen {
  height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: #94a3b8;
  background: #090d16;
}
.spinner {
  width: 34px;
  height: 34px;
  border: 3px solid #1e293b;
  border-top-color: #38bdf8;
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
.loading-hint { font-size: 12px; color: #64748b; }
@keyframes spin { to { transform: rotate(360deg); } }

/* Mobile App-like Layout (< 768px) */
@media (max-width: 768px) {
  .main-content {
    position: relative;
    padding-bottom: calc(58px + env(safe-area-inset-bottom, 0px));
  }
  .left-panel {
    width: 100%;
    max-width: none;
    min-width: 0;
    height: 100%;
  }
  .right-panel {
    display: none;
    width: 100%;
    height: 100%;
  }
  .main-content.mobile-detail-open .left-panel {
    display: none;
  }
  .main-content.mobile-detail-open .right-panel {
    display: flex;
  }
  .mobile-back-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 14px;
    background: #111827;
    border-bottom: 1px solid rgba(148, 163, 184, 0.16);
    cursor: pointer;
    flex-shrink: 0;
  }
  .back-arrow {
    color: #38bdf8;
    font-size: 13px;
    font-weight: 700;
  }
  .back-sym {
    font-size: 12px;
    color: #cbd5e1;
    font-weight: 600;
  }
  .right-panel :deep(.kline-panel) {
    min-height: 480px;
    height: auto;
    flex-shrink: 0;
  }
  .mobile-bottom-nav {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 40;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    padding: 6px 12px calc(6px + env(safe-area-inset-bottom, 0px));
    background: rgba(11, 16, 29, 0.96);
    backdrop-filter: blur(12px);
    border-top: 1px solid rgba(148, 163, 184, 0.18);
  }
  .m-nav-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    height: 44px;
    border-radius: 10px;
    border: 1px solid rgba(148, 163, 184, 0.15);
    background: rgba(30, 41, 59, 0.55);
    color: #94a3b8;
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
  }
  .m-nav-btn.active {
    background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
    border-color: #60a5fa;
    color: #ffffff;
  }
  .m-nav-ico { font-size: 15px; }
  .m-buy-badge {
    display: inline-block;
    margin-left: 3px;
    padding: 1px 6px;
    border-radius: 99px;
    font-size: 10px;
    background: #10b981;
    color: #052e16;
    font-weight: 800;
  }
}
</style>
