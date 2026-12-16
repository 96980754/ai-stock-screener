<template>
  <header class="top-shell" v-if="data">
    <!-- Row 1: Prominent Primary Navigation Bar -->
    <div class="nav-bar">
      <div class="nav-brand">
        <span class="brand-logo">⚡</span>
        <span class="brand-name">AI选股器</span>
        <span class="date-label" :title="dateTooltip">
          数据日 {{ data.trade_date }}
          <small v-if="dateStatusTag" class="date-status" :class="dateStatusCls">{{ dateStatusTag }}</small>
        </span>
        <span
          v-if="data.regime"
          class="regime-badge"
          :class="'regime-' + data.regime.toLowerCase()"
          :title="'站上MA20占比 ' + ((data.pct_above_ma20 || 0) * 100).toFixed(1) + '%'"
        >
          {{ regimeLabel[data.regime] || data.regime }}
          <small v-if="data.pct_above_ma20 != null">{{ (data.pct_above_ma20 * 100).toFixed(0) }}%</small>
        </span>
      </div>

      <!-- Desktop Primary View Tabs + Subscribe Button -->
      <div class="nav-right">
        <nav class="main-tabs">
          <button
            class="main-tab"
            :class="{ active: activeView === 'screening' }"
            @click="$emit('view-change', 'screening')"
          >
            <span class="tab-ico">📋</span>
            <span>今日选股</span>
            <span v-if="signalCount > 0" class="tab-badge">{{ signalCount }}</span>
          </button>
          <button
            class="main-tab track-tab"
            :class="{ active: activeView === 'tracking' }"
            @click="$emit('view-change', 'tracking')"
          >
            <span class="tab-ico">🎯</span>
            <span>开盘验证 &amp; 追踪</span>
            <span v-if="buyOkCount > 0" class="tab-badge badge-green">{{ buyOkCount }}买点</span>
            <span v-else class="tab-dot"></span>
          </button>
        </nav>

        <button class="sub-btn" @click="$emit('open-subscribe')" title="微信扫码订阅每日自动推送">
          <span>🔔</span>
          <span class="sub-txt">微信订阅</span>
        </button>
      </div>
    </div>

    <!-- Row 2: Compact Market Sentiment & Top Sectors Strip -->
    <div class="mood-bar">
      <div class="mood-metrics">
        <span class="metric-pill">
          <span class="m-k">成交</span>
          <strong>{{ fmtAmount(data.total_amount) }}</strong>
          <span :class="deltaClass(data.amount_delta)" class="m-delta">{{ fmtDelta(data.amount_delta, data.amount_delta_pct) }}</span>
        </span>
        <span class="metric-pill">
          <span class="breadth-up">↑{{ data.breadth?.up || 0 }}</span>
          <span class="breadth-flat">·{{ data.breadth?.flat || 0 }}</span>
          <span class="breadth-down">↓{{ data.breadth?.down || 0 }}</span>
        </span>
        <span class="metric-pill emotion-pill">
          <span title="涨停">🔴{{ data.emotion?.limit_up_count || 0 }}</span>
          <span title="跌停">🟢{{ data.emotion?.limit_down_count || 0 }}</span>
          <span class="broken" title="炸板率">💥{{ (data.emotion?.broken_board_rate || 0).toFixed(0) }}%</span>
          <span class="max-board" title="最高连板">{{ data.emotion?.max_continuous_up || '-' }}板</span>
        </span>
      </div>

      <div class="sector-scroll" v-if="data.top_sectors?.length">
        <span
          v-for="sec in (data.top_sectors || []).slice(0, 5)"
          :key="sec.sector_name"
          class="sector-pill"
          :class="{ active: activeSector === sec.sector_name }"
          @click="$emit('sector-click', sec.sector_name === activeSector ? null : sec.sector_name)"
          :title="`${sec.sector_name} ${sec.pct_chg >= 0 ? '+' : ''}${sec.pct_chg?.toFixed(2)}% | 候选${sec.candidate_count || 0}只`"
        >
          {{ sec.sector_name }}
          <small>{{ sec.pct_chg >= 0 ? '+' : '' }}{{ sec.pct_chg?.toFixed(1) }}%</small>
        </span>
      </div>
    </div>
  </header>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  data: { type: Object, default: null },
  activeSector: { type: String, default: null },
  activeView: { type: String, default: 'screening' },
  signalCount: { type: Number, default: 0 },
  buyOkCount: { type: Number, default: 0 },
})
defineEmits(['sector-click', 'view-change', 'open-subscribe'])

const regimeLabel = { OFFENSE: '进攻55%', NEUTRAL: '震荡60%', DEFENSE: '防守30%' }

const dateMeta = computed(() => {
  const td = props.data?.trade_date
  if (!td) return { tag: '', cls: '', tip: '' }
  try {
    const now = new Date()
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      weekday: 'short',
      hour12: false,
    }).formatToParts(now)
    const get = (t) => parts.find((p) => p.type === t)?.value || ''
    const todayStr = `${get('year')}-${get('month')}-${get('day')}`
    const hhmm = Number(get('hour')) * 60 + Number(get('minute'))
    const wd = get('weekday')
    const isWeekday = !['Sat', 'Sun'].includes(wd)
    const schedTip = '每日自动更新：09:26 开盘验证 · 14:30 尾盘预扫 · 15:35~16:10 正式收盘'
    if (td === todayStr) {
      if (hhmm < 15 * 60 + 35) {
        return { tag: '尾盘预扫', cls: 'ds-preview', tip: `当日 14:30 尾盘预扫描数据；15:35~16:10 将覆盖为正式收盘。${schedTip}` }
      }
      return { tag: '今日收盘', cls: 'ds-today', tip: `当日正式收盘数据。${schedTip}` }
    }
    if (td < todayStr && isWeekday) {
      if (hhmm < 14 * 60 + 30) {
        return { tag: '盘中·14:30更新今日', cls: 'ds-prev', tip: `今日尚未收盘，当前显示上一交易日(${td})收盘选股。${schedTip}` }
      }
      if (hhmm < 15 * 60 + 35) {
        return { tag: '待更新·15:35收盘', cls: 'ds-prev', tip: `当前显示上一交易日(${td})数据。${schedTip}` }
      }
    }
    return { tag: '收盘', cls: 'ds-closed', tip: `最近交易日(${td})收盘数据。${schedTip}` }
  } catch {
    return { tag: '', cls: '', tip: '' }
  }
})

const dateStatusTag = computed(() => dateMeta.value.tag)
const dateStatusCls = computed(() => dateMeta.value.cls)
const dateTooltip = computed(() => dateMeta.value.tip)

function fmtAmount(v) {
  if (v == null) return '-'
  if (v >= 1e12) return (v / 1e12).toFixed(2) + '万亿'
  if (v >= 1e8) return (v / 1e8).toFixed(0) + '亿'
  return v.toLocaleString()
}
function fmtDelta(d, pct) {
  if (d == null) return ''
  const sign = d >= 0 ? '+' : ''
  const pctStr = pct != null ? `${sign}${pct.toFixed(1)}%` : ''
  return pctStr
}
const deltaClass = (d) => ({ 'delta-up': d > 0, 'delta-down': d < 0 })
</script>

<style scoped>
.top-shell {
  background: linear-gradient(180deg, #111827 0%, #0d1322 100%);
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
  flex-shrink: 0;
}

.nav-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 16px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.08);
}

.nav-brand {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.brand-logo {
  font-size: 16px;
}

.brand-name {
  font-size: 15px;
  font-weight: 800;
  letter-spacing: 0.3px;
  background: linear-gradient(90deg, #f8fafc, #38bdf8);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
}

.date-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
  color: #93c5fd;
  background: rgba(59, 130, 246, 0.14);
  border: 1px solid rgba(59, 130, 246, 0.3);
  padding: 2px 7px;
  border-radius: 5px;
  font-variant-numeric: tabular-nums;
}
.date-status {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
}
.ds-prev { background: rgba(245, 158, 11, 0.18); color: #fcd34d; }
.ds-preview { background: rgba(56, 189, 248, 0.22); color: #7dd3fc; }
.ds-today { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; }
.ds-closed { background: rgba(148, 163, 184, 0.16); color: #cbd5e1; }

.regime-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 5px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.regime-offense { background: rgba(239, 68, 68, 0.16); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.35); }
.regime-neutral { background: rgba(245, 158, 11, 0.16); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.35); }
.regime-defense { background: rgba(16, 185, 129, 0.16); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.35); }

.nav-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sub-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 11px;
  border-radius: 8px;
  border: 1px solid rgba(34, 197, 94, 0.45);
  background: rgba(34, 197, 94, 0.14);
  color: #bbf7d0;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.15s;
}
.sub-btn:hover {
  background: rgba(34, 197, 94, 0.25);
  border-color: #4ade80;
  color: #fff;
}

.main-tabs {
  display: flex;
  align-items: center;
  gap: 8px;
}

.main-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(30, 41, 59, 0.65);
  color: #cbd5e1;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.16s ease;
}

.main-tab:hover {
  border-color: rgba(56, 189, 248, 0.55);
  color: #f8fafc;
  background: rgba(30, 41, 59, 0.95);
}

.main-tab.active {
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  border-color: #60a5fa;
  color: #ffffff;
  box-shadow: 0 2px 10px rgba(37, 99, 235, 0.35);
}

.main-tab.track-tab:not(.active) {
  border-color: rgba(16, 185, 129, 0.42);
  background: rgba(16, 185, 129, 0.1);
  color: #a7f3d0;
}

.main-tab.track-tab.active {
  background: linear-gradient(135deg, #059669 0%, #047857 100%);
  border-color: #34d399;
  color: #ffffff;
  box-shadow: 0 2px 10px rgba(16, 185, 129, 0.35);
}

.tab-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 10px;
  background: rgba(15, 23, 42, 0.45);
  color: #e2e8f0;
  font-variant-numeric: tabular-nums;
}

.tab-badge.badge-green {
  background: rgba(16, 185, 129, 0.28);
  color: #ecfdf5;
  border: 1px solid rgba(52, 211, 153, 0.5);
}

.tab-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #34d399;
}

.mood-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 16px;
  font-size: 12px;
  color: #cbd5e1;
}

.mood-metrics {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.metric-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 5px;
  background: rgba(30, 41, 59, 0.55);
  border: 1px solid rgba(148, 163, 184, 0.12);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.m-k { color: #94a3b8; font-size: 11px; }
.m-delta { font-size: 11px; font-weight: 600; }
.delta-up { color: #f87171; }
.delta-down { color: #34d399; }
.breadth-up { color: #f87171; font-weight: 600; }
.breadth-flat { color: #94a3b8; }
.breadth-down { color: #34d399; font-weight: 600; }
.broken { color: #fbbf24; }
.max-board { color: #a78bfa; font-weight: 600; }

.sector-scroll {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
}
.sector-scroll::-webkit-scrollbar { display: none; }

.sector-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 99px;
  font-size: 11px;
  background: rgba(30, 41, 59, 0.8);
  border: 1px solid rgba(148, 163, 184, 0.18);
  color: #cbd5e1;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.14s;
}
.sector-pill small { color: #f87171; font-weight: 600; }
.sector-pill:hover { border-color: #38bdf8; color: #f8fafc; }
.sector-pill.active {
  background: rgba(56, 189, 248, 0.2);
  border-color: #38bdf8;
  color: #e0f2fe;
}

@media (max-width: 768px) {
  .nav-bar {
    padding: 8px 12px;
  }
  .sub-btn {
    padding: 4px 8px;
    font-size: 11px;
  }
  .main-tabs {
    display: none; /* Replaced by fixed thumb-friendly mobile bottom nav */
  }
  .mood-bar {
    flex-direction: column;
    align-items: stretch;
    gap: 6px;
    padding: 6px 12px 8px;
  }
  .mood-metrics {
    gap: 6px;
    overflow-x: auto;
    flex-wrap: nowrap;
    scrollbar-width: none;
  }
  .mood-metrics::-webkit-scrollbar { display: none; }
  .metric-pill { font-size: 11px; padding: 2px 7px; }
}
</style>
