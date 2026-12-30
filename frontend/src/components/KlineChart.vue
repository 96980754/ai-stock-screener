<template>
  <div class="kline-panel">
    <div class="chart-header" v-if="stock">
      <div class="stock-title">
        <span class="sym">{{ stock.symbol }}</span>
        <span class="nm">{{ stock.name }}</span>
        <span class="board-badge">{{ stock.board }}</span>
        <span class="sector-badge" v-if="stock.sector_name">{{ stock.sector_name }}</span>
        <span
          class="fund-banner"
          v-if="stock.holder_chg_pct != null || stock.roe_ann != null || stock.roe != null || stock.pb != null"
        >
          <span v-if="stock.holder_chg_pct != null" :class="stock.holder_chg_pct < 0 ? 'fb-good' : 'fb-warn'">
            户数{{ stock.holder_chg_pct > 0 ? '+' : '' }}{{ stock.holder_chg_pct.toFixed(1) }}%
          </span>
          <span v-if="stock.roe_ann != null || stock.roe != null">
            {{ stock.roe_ann != null ? '年化ROE' : 'ROE' }} {{ (stock.roe_ann ?? stock.roe).toFixed(1) }}%
          </span>
          <span v-if="stock.pb != null">PB {{ stock.pb.toFixed(2) }}</span>
        </span>
        <button class="fav-btn" :class="{ favorited: stock.is_favorited }" @click="$emit('toggle-favorite')" title="收藏/取消收藏 (F)">
          {{ stock.is_favorited ? '★' : '☆' }}
        </button>
      </div>
      <div class="header-right">
        <div
          class="stop-banner"
          v-if="effectiveStop"
          @click="copyStopPrice"
          :title="'点击复制结构止损价 ' + effectiveStop.toFixed(2)"
        >
          <span>🛑 结构止损</span>
          <strong class="stop-val">{{ effectiveStop.toFixed(2) }}</strong>
          <span class="stop-dist" v-if="stopDistPct != null">
            (距现价 {{ stopDistPct >= 0 ? '-' : '+' }}{{ Math.abs(stopDistPct).toFixed(1) }}%)
          </span>
          <span class="copied-tip" v-if="copied === 'stop'">已复制</span>
        </div>
        <div
          class="tp-banner"
          v-if="effectiveTp"
          @click="copyPrice(effectiveTp, 'tp')"
          :title="'点击复制目标止盈价 ' + effectiveTp.toFixed(2)"
        >
          <span>🎯 目标止盈</span>
          <strong class="tp-val">{{ effectiveTp.toFixed(2) }}</strong>
          <span class="tp-dist" v-if="tpDistPct != null">
            (距现价 {{ tpDistPct >= 0 ? '+' : '-' }}{{ Math.abs(tpDistPct).toFixed(1) }}%)
          </span>
          <span class="copied-tip" v-if="copied === 'tp'">已复制</span>
        </div>
        <div
          class="rr-banner"
          v-if="rrRatio != null"
          :class="rrRatio >= 2.0 ? 'rr-great' : rrRatio >= 1.5 ? 'rr-ok' : 'rr-low'"
          :title="`上涨空间 +${tpDistPct?.toFixed(1)}% ÷ 止损风险 ${stopDistPct?.toFixed(1)}% = ${rrRatio.toFixed(2)}:1`"
        >
          <span>⚖ 盈亏比</span>
          <strong class="rr-val">{{ rrRatio.toFixed(2) }}:1</strong>
        </div>
        <div class="fsm-pill" v-if="fsm" :class="'fsm-' + (fsm.fsm_20_60 || 'chop').toLowerCase()" :title="`短波段EMA12/50: ${fsm.fsm_12_50} | 大周期EMA20/60: ${fsm.fsm_20_60}`">
          <span>{{ fsmLabel(fsm.fsm_20_60) }}</span>
          <span v-if="fsm.rsi14 != null" class="rsi-txt" :class="{ 'rsi-hot': fsm.rsi_overbought }">
            RSI14={{ fsm.rsi14 }} (止盈线≥{{ fsm.rsi_tp_thresh }})
            <strong v-if="fsm.rsi_overbought">⚠ 超买止盈</strong>
          </span>
        </div>
        <div class="risk-flags" v-if="stock.risk_flags?.length">
          <span v-for="f in stock.risk_flags" :key="f" class="risk-pill">⚠ {{ f }}</span>
        </div>
      </div>
    </div>

    <div class="chart-body">
      <div ref="mainChartRef" class="main-chart"></div>
      <div ref="volumeChartRef" class="volume-chart"></div>
      <div ref="macdChartRef" class="macd-chart"></div>
    </div>

    <!-- Signal markers info panel -->
    <div class="signal-info" v-if="activeMarker">
      <div class="marker-date">📌 {{ activeMarker.trade_date }}</div>
      <div class="marker-tags">
        <span v-for="t in activeMarker.tags" :key="t" class="mtag">{{ t }}</span>
        <span class="mscore">{{ activeMarker.total_score?.toFixed(1) }}分</span>
      </div>
      <div class="marker-reasons">
        <div v-for="r in activeMarker.reasons" :key="r" class="mreason">• {{ r }}</div>
      </div>
      <div class="marker-returns" v-if="activeMarker.ret_5d != null">
        后续: D1 <span :class="retClass(activeMarker.ret_1d)">{{ fmtRet(activeMarker.ret_1d) }}</span>
        D3 <span :class="retClass(activeMarker.ret_3d)">{{ fmtRet(activeMarker.ret_3d) }}</span>
        D5 <span :class="retClass(activeMarker.ret_5d)">{{ fmtRet(activeMarker.ret_5d) }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onUnmounted, nextTick, computed } from 'vue'
import * as echarts from 'echarts'

const props = defineProps({
  stock: { type: Object, default: null },
  bars: { type: Array, default: () => [] },
  signalMarkers: { type: Array, default: () => [] },
  fsm: { type: Object, default: null },
  structStop: { type: Number, default: null },
  takeProfit: { type: Number, default: null },
})

const copied = ref('')
const activeMarker = ref(null)

const effectiveStop = computed(() => {
  if (props.structStop != null && props.structStop > 0) return Number(props.structStop)
  if (activeMarker.value?.struct_stop != null && activeMarker.value.struct_stop > 0) {
    return Number(activeMarker.value.struct_stop)
  }
  return null
})

const effectiveTp = computed(() => {
  if (props.takeProfit != null && props.takeProfit > 0) return Number(props.takeProfit)
  if (activeMarker.value?.take_profit != null && activeMarker.value.take_profit > 0) {
    return Number(activeMarker.value.take_profit)
  }
  return null
})

const stopDistPct = computed(() => {
  if (!effectiveStop.value || !props.bars?.length) return null
  const lastClose = Number(props.bars[props.bars.length - 1]?.close || 0)
  if (lastClose <= 0) return null
  return ((lastClose - effectiveStop.value) / lastClose) * 100
})

const tpDistPct = computed(() => {
  if (!effectiveTp.value || !props.bars?.length) return null
  const lastClose = Number(props.bars[props.bars.length - 1]?.close || 0)
  if (lastClose <= 0) return null
  return ((effectiveTp.value - lastClose) / lastClose) * 100
})

const rrRatio = computed(() => {
  if (stopDistPct.value == null || tpDistPct.value == null) return null
  if (stopDistPct.value <= 0 || tpDistPct.value <= 0) return null
  return tpDistPct.value / stopDistPct.value
})

async function copyPrice(val, tag) {
  if (!val) return
  try {
    await navigator.clipboard.writeText(val.toFixed(2))
    copied.value = tag
    setTimeout(() => { copied.value = '' }, 1200)
  } catch { /* ignore clipboard errors */ }
}

function copyStopPrice() {
  return copyPrice(effectiveStop.value, 'stop')
}

function fsmLabel(st) {
  if (st === 'BULL') return '🟢 多头态'
  if (st === 'BEAR') return '🔴 空头态'
  return '🟡 震荡态'
}
defineEmits(['toggle-favorite'])

const mainChartRef = ref(null)
const volumeChartRef = ref(null)
const macdChartRef = ref(null)
let mainChart = null
let volumeChart = null
let macdChart = null

// Find the most recent signal marker to display
watch(() => props.signalMarkers, (markers) => {
  activeMarker.value = markers?.length ? markers[markers.length - 1] : null
}, { immediate: true })

function retClass(v) { return v > 0 ? 'ret-up' : v < 0 ? 'ret-down' : '' }
function fmtRet(v) { return v != null ? (v >= 0 ? '+' : '') + v.toFixed(2) + '%' : '-' }

function buildOptions() {
  const bars = props.bars
  if (!bars.length) return null

  const dates = bars.map(b => b.trade_date)
  const ohlc = bars.map(b => [b.open, b.close, b.low, b.high])
  const volumes = bars.map(b => b.volume)
  const volColors = bars.map(b => (b.close >= b.open) ? '#ef444499' : '#22c55e99')

  const ma5 = bars.map(b => b.ma5)
  const ma10 = bars.map(b => b.ma10)
  const ma20 = bars.map(b => b.ma20)
  const ma60 = bars.map(b => b.ma60)
  const bollU = bars.map(b => b.boll_upper)
  const bollM = bars.map(b => b.boll_mid)
  const bollL = bars.map(b => b.boll_lower)

  // Signal marker points
  const markerData = (props.signalMarkers || []).map(m => {
    const idx = dates.indexOf(m.trade_date)
    if (idx < 0) return null
    return {
      coord: [idx, bars[idx].low * 0.985],
      value: m.total_score?.toFixed(0) + '分',
      itemStyle: { color: '#ffd700' },
    }
  }).filter(Boolean)

  const lineItems = []
  if (effectiveStop.value) {
    lineItems.push({
      yAxis: effectiveStop.value,
      lineStyle: { color: '#ff4d4f', width: 1.6, type: 'dashed' },
      label: {
        show: true,
        position: 'insideEndBottom',
        formatter: () => {
          const distStr = stopDistPct.value != null
            ? ` (${stopDistPct.value >= 0 ? '-' : '+'}${Math.abs(stopDistPct.value).toFixed(1)}%)`
            : ''
          return `🛑 止损 ${effectiveStop.value.toFixed(2)}${distStr}`
        },
        color: '#fff',
        backgroundColor: '#dc2626dd',
        padding: [2, 6],
        borderRadius: 3,
        fontSize: 11,
        fontWeight: 'bold',
      },
    })
  }
  if (effectiveTp.value) {
    lineItems.push({
      yAxis: effectiveTp.value,
      lineStyle: { color: '#10b981', width: 1.6, type: 'dashed' },
      label: {
        show: true,
        position: 'insideEndTop',
        formatter: () => {
          const distStr = tpDistPct.value != null
            ? ` (${tpDistPct.value >= 0 ? '+' : '-'}${Math.abs(tpDistPct.value).toFixed(1)}%)`
            : ''
          return `🎯 止盈 ${effectiveTp.value.toFixed(2)}${distStr}`
        },
        color: '#052e16',
        backgroundColor: '#34d399ee',
        padding: [2, 6],
        borderRadius: 3,
        fontSize: 11,
        fontWeight: 'bold',
      },
    })
  }
  const stopLine = lineItems.length
    ? { silent: true, symbol: ['none', 'none'], data: lineItems }
    : undefined

  const mainOption = {
    animation: false,
    backgroundColor: '#0d0d1a',
    legend: {
      top: 4,
      left: 60,
      itemWidth: 12,
      itemHeight: 6,
      textStyle: { color: '#94a3b8', fontSize: 10 },
      data: ['MA5', 'MA10', 'MA20', 'MA60', 'BOLL上', 'BOLL中', 'BOLL下'],
      selected: { 'BOLL上': false, 'BOLL中': false, 'BOLL下': false },
    },
    grid: { left: 60, right: 20, top: 28, bottom: 24 },
    xAxis: { type: 'category', data: dates, axisLabel: { color: '#666', fontSize: 10 }, axisLine: { lineStyle: { color: '#333' } }, splitLine: { show: false } },
    yAxis: { scale: true, axisLabel: { color: '#888', fontSize: 10 }, splitLine: { lineStyle: { color: '#1a1a3a' } } },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#1a1a2eee',
      borderColor: '#333',
      textStyle: { color: '#ddd', fontSize: 11 },
    },
    series: [
      { name: 'K线', type: 'candlestick', data: ohlc, itemStyle: { color: '#ef4444', color0: '#22c55e', borderColor: '#ef4444', borderColor0: '#22c55e' },
        markPoint: markerData.length ? { symbol: 'triangle', symbolSize: 14, data: markerData, label: { show: true, fontSize: 9, color: '#ffd700', position: 'bottom' } } : undefined,
        markLine: stopLine },
      { name: 'MA5', type: 'line', data: ma5, smooth: true, itemStyle: { color: '#ffffff' }, lineStyle: { width: 1.2, color: '#ffffff' }, symbol: 'none' },
      { name: 'MA10', type: 'line', data: ma10, smooth: true, itemStyle: { color: '#facc15' }, lineStyle: { width: 1.2, color: '#facc15' }, symbol: 'none' },
      { name: 'MA20', type: 'line', data: ma20, smooth: true, itemStyle: { color: '#e879f9' }, lineStyle: { width: 1.2, color: '#e879f9' }, symbol: 'none' },
      { name: 'MA60', type: 'line', data: ma60, smooth: true, itemStyle: { color: '#38bdf8' }, lineStyle: { width: 1.2, color: '#38bdf8' }, symbol: 'none' },
      { name: 'BOLL上', type: 'line', data: bollU, smooth: true, itemStyle: { color: '#94a3b8' }, lineStyle: { width: 1, color: '#94a3b8', type: 'dashed' }, symbol: 'none' },
      { name: 'BOLL中', type: 'line', data: bollM, smooth: true, itemStyle: { color: '#64748b' }, lineStyle: { width: 1, color: '#64748b', type: 'dotted' }, symbol: 'none' },
      { name: 'BOLL下', type: 'line', data: bollL, smooth: true, itemStyle: { color: '#94a3b8' }, lineStyle: { width: 1, color: '#94a3b8', type: 'dashed' }, symbol: 'none' },
    ],
    dataZoom: [{ type: 'inside', xAxisIndex: 0, start: Math.max(0, 100 - Math.min(100, (100 / dates.length) * 60)), end: 100 }],
  }

  const volumeOption = {
    animation: false,
    backgroundColor: '#0d0d1a',
    grid: { left: 60, right: 20, top: 8, bottom: 20 },
    xAxis: { type: 'category', data: dates, show: false },
    yAxis: { scale: true, axisLabel: { color: '#666', fontSize: 10, formatter: v => v >= 1e8 ? (v / 1e8).toFixed(0) + '亿' : v >= 1e4 ? (v / 1e4).toFixed(0) + '万' : v }, splitLine: { lineStyle: { color: '#1a1a3a' } } },
    series: [{
      type: 'bar', data: volumes.map((v, i) => ({ value: v, itemStyle: { color: volColors[i] } })),
    }],
    dataZoom: [{ type: 'inside', xAxisIndex: 0, start: Math.max(0, 100 - Math.min(100, (100 / dates.length) * 60)), end: 100 }],
  }

  const macdDif = bars.map(b => b.macd_dif)
  const macdDea = bars.map(b => b.macd_dea)
  const macdHist = bars.map(b => b.macd_hist)

  const macdOption = {
    animation: false,
    backgroundColor: '#0d0d1a',
    grid: { left: 60, right: 20, top: 8, bottom: 20 },
    xAxis: { type: 'category', data: dates, axisLabel: { color: '#555', fontSize: 9 }, axisLine: { lineStyle: { color: '#333' } } },
    yAxis: { scale: true, axisLabel: { color: '#666', fontSize: 10 }, splitLine: { lineStyle: { color: '#1a1a3a' } } },
    series: [
      { name: 'DIF', type: 'line', data: macdDif, itemStyle: { color: '#ffffff' }, lineStyle: { width: 1.2, color: '#ffffff' }, symbol: 'none' },
      { name: 'DEA', type: 'line', data: macdDea, itemStyle: { color: '#facc15' }, lineStyle: { width: 1.2, color: '#facc15' }, symbol: 'none' },
      { name: 'MACD', type: 'bar', data: macdHist.map(v => ({ value: v, itemStyle: { color: v >= 0 ? '#ef4444aa' : '#22c55eaa' } })) },
    ],
    dataZoom: [{ type: 'inside', xAxisIndex: 0, start: Math.max(0, 100 - Math.min(100, (100 / dates.length) * 60)), end: 100 }],
  }

  return { mainOption, volumeOption, macdOption }
}

function renderCharts() {
  const opts = buildOptions()
  if (!opts) return

  if (mainChart) mainChart.setOption(opts.mainOption, true)
  if (volumeChart) volumeChart.setOption(opts.volumeOption, true)
  if (macdChart) macdChart.setOption(opts.macdOption, true)

  // Connect dataZoom
  if (mainChart && volumeChart && macdChart) {
    echarts.connect([mainChart, volumeChart, macdChart])
  }
}

function initCharts() {
  if (mainChartRef.value && !mainChart) mainChart = echarts.init(mainChartRef.value, 'dark')
  if (volumeChartRef.value && !volumeChart) volumeChart = echarts.init(volumeChartRef.value, 'dark')
  if (macdChartRef.value && !macdChart) macdChart = echarts.init(macdChartRef.value, 'dark')
}

watch(() => [props.bars, props.signalMarkers, props.structStop, props.takeProfit], async () => {
  await nextTick()
  initCharts()
  renderCharts()
}, { deep: true })

let resizeObserver = null
onMounted(() => {
  initCharts()
  renderCharts()
  resizeObserver = new ResizeObserver(() => {
    mainChart?.resize()
    volumeChart?.resize()
    macdChart?.resize()
  })
  if (mainChartRef.value?.parentElement) resizeObserver.observe(mainChartRef.value.parentElement)
})
onUnmounted(() => {
  resizeObserver?.disconnect()
  mainChart?.dispose()
  volumeChart?.dispose()
  macdChart?.dispose()
})
</script>

<style scoped>
.kline-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #0d0d1a;
  overflow: hidden;
}
.chart-header { padding: 8px 14px; border-bottom: 1px solid #2a2a4a; }
.stock-title { display: flex; gap: 8px; align-items: center; }
.sym { color: #ffd700; font-size: 15px; font-weight: bold; font-family: 'Cascadia Code', monospace; }
.nm { color: #ddd; font-size: 14px; }
.board-badge { font-size: 10px; padding: 1px 6px; border-radius: 3px; background: #2a2a4a; color: #888; }
.sector-badge { font-size: 10px; padding: 1px 6px; border-radius: 3px; background: #3a2a10; color: #ffd700; }
.fund-banner {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 10px;
  padding: 1px 7px;
  border-radius: 3px;
  background: rgba(30, 41, 59, 0.85);
  border: 1px solid rgba(148, 163, 184, 0.25);
  color: #cbd5e1;
  font-variant-numeric: tabular-nums;
}
.fb-good { color: #5eead4; font-weight: 700; }
.fb-warn { color: #fcd34d; }
.fav-btn {
  margin-left: auto;
  font-size: 20px;
  background: transparent;
  border: none;
  cursor: pointer;
  color: #555;
  transition: all 0.15s;
}
.fav-btn:hover { color: #ffd700; transform: scale(1.2); }
.fav-btn.favorited { color: #ffd700; }
.risk-flags { margin-top: 4px; }
.risk-pill { font-size: 10px; padding: 1px 6px; border-radius: 3px; background: #4a2020; color: #ff8888; margin-right: 4px; }
.header-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 4px; }
.stop-banner {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  padding: 2px 9px;
  border-radius: 4px;
  background: rgba(220, 38, 38, 0.2);
  border: 1px solid rgba(239, 68, 68, 0.65);
  color: #fecaca;
  cursor: pointer;
  font-variant-numeric: tabular-nums;
  transition: background 0.15s;
}
.stop-banner:hover { background: rgba(220, 38, 38, 0.34); }
.stop-val { color: #ff6b6b; font-size: 13px; font-weight: 800; }
.stop-dist { color: #fca5a5; font-size: 11px; }
.tp-banner {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  padding: 2px 9px;
  border-radius: 4px;
  background: rgba(16, 185, 129, 0.16);
  border: 1px solid rgba(52, 211, 153, 0.55);
  color: #a7f3d0;
  cursor: pointer;
  font-variant-numeric: tabular-nums;
  transition: background 0.15s;
}
.tp-banner:hover { background: rgba(16, 185, 129, 0.3); }
.tp-val { color: #34d399; font-size: 13px; font-weight: 800; }
.tp-dist { color: #6ee7b7; font-size: 11px; }
.rr-banner {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  padding: 2px 9px;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
}
.rr-banner.rr-great { background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.55); color: #6ee7b7; }
.rr-banner.rr-ok { background: rgba(56, 189, 248, 0.16); border: 1px solid rgba(56, 189, 248, 0.55); color: #7dd3fc; }
.rr-banner.rr-low { background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(251, 191, 36, 0.55); color: #fcd34d; }
.rr-val { font-size: 13px; font-weight: 800; }
.copied-tip { font-size: 10px; background: #10b981; color: #052e16; padding: 0 4px; border-radius: 3px; font-weight: 700; }
.fsm-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
  border: 1px solid #334155;
  background: rgba(30, 41, 59, 0.7);
  color: #cbd5e1;
}
.fsm-bull { border-color: rgba(16, 185, 129, 0.45); background: rgba(16, 185, 129, 0.12); color: #6ee7b7; }
.fsm-chop { border-color: rgba(245, 158, 11, 0.45); background: rgba(245, 158, 11, 0.12); color: #fcd34d; }
.fsm-bear { border-color: rgba(239, 68, 68, 0.45); background: rgba(239, 68, 68, 0.12); color: #fca5a5; }
.rsi-txt { color: #94a3b8; font-variant-numeric: tabular-nums; }
.rsi-hot { color: #fbbf24; font-weight: 700; }

.chart-body { flex: 1; display: flex; flex-direction: column; min-height: 0; }
.main-chart { flex: 5; min-height: 200px; }
.volume-chart { flex: 1.5; min-height: 60px; }
.macd-chart { flex: 1.5; min-height: 60px; }

.signal-info {
  padding: 8px 14px;
  border-top: 1px solid #2a2a4a;
  font-size: 12px;
  color: #ccc;
  max-height: 120px;
  overflow-y: auto;
}
.marker-date { color: #ffd700; font-weight: bold; margin-bottom: 4px; }
.marker-tags { display: flex; gap: 4px; align-items: center; margin-bottom: 4px; }
.mtag { padding: 1px 6px; border-radius: 3px; background: #3a3a6a; color: #aad; font-size: 10px; }
.mscore { color: #ffd700; font-weight: bold; margin-left: 8px; }
.mreason { color: #aaa; }
.marker-returns { margin-top: 4px; }
.ret-up { color: #ff4444; font-weight: bold; }
.ret-down { color: #00cc66; font-weight: bold; }
</style>
