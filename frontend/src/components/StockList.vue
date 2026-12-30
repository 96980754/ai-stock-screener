<template>
  <div class="stock-list-panel">
    <div class="list-header">
      <div class="tag-tabs">
        <button
          v-for="(label, key) in tagLabels"
          :key="key"
          :class="{ active: activeTag === key }"
          @click="$emit('tag-change', key)"
          :title="tagHotkeys[key]"
        >
          {{ label }}
          <small v-if="tagCounts[key] != null">({{ tagCounts[key] }})</small>
        </button>
        <button
          :class="{ active: favoritesOnly }"
          @click="$emit('toggle-favorites-only')"
          title="只看自选 (F)"
        >
          ⭐ 自选
          <small v-if="favoritesCount != null">({{ favoritesCount }})</small>
        </button>
      </div>
      <div class="portfolio-guard" title="9年跨周期(2018-2026)验证主轨💎低波价值：年化ROE>10%、申万一级≤1只、5日同股冷却、每日≤3只(宽度<15%暂停/恐慌日≤2)；总持仓≤6槽；风控 -6%止损 / +6%收盘抬至保本 / +15%止盈 / T+15到期">
        <span>🛡️ 💎主轨≤3只/日</span>
        <span>申万一级≤1·5日冷却</span>
        <span>-6%/+6%保本/+15%</span>
        <span>冰点&lt;15%暂停</span>
      </div>
    </div>

    <div class="list-body" ref="listRef">
      <div
        v-for="(item, idx) in items"
        :key="item.symbol"
        class="stock-row"
        :class="{ selected: idx === selectedIndex, 'not-tradable': !item.is_tradable }"
        @click="$emit('select', idx)"
        :ref="el => { if (idx === selectedIndex) selectedEl = el }"
      >
        <div class="row-main">
          <div class="stock-id">
            <span class="symbol">{{ item.symbol?.split('.')[0] }}</span>
            <span class="name" :title="item.name">{{ item.name }}</span>
          </div>
          <div class="stock-metrics">
            <span class="pct" :class="pctClass(item.pct_chg)">{{ fmtPct(item.pct_chg) }}</span>
            <span class="vol-ratio" :title="'量比'">{{ (item.vol_ratio || 0).toFixed(2) }}</span>
            <span class="score">{{ (item.total_score || 0).toFixed(0) }}分</span>
          </div>
        </div>
        <div class="row-tags">
          <span
            v-for="t in (item.tags || []).slice(0, 3)"
            :key="t"
            class="tag-chip"
            :class="'tag-' + t.toLowerCase().replace(/_/g, '-')"
          >{{ tagShort[t] || t }}</span>
          <span v-if="item.is_favorited" class="fav-star" title="已收藏">⭐</span>
          <span v-if="!item.is_tradable" class="untradable-badge" title="一字板不可交易">🔒</span>
          <span class="row-levels" v-if="item.struct_stop || calcRR(item) != null">
            <span
              v-if="calcRR(item) != null"
              class="rr-chip"
              :class="rrCls(calcRR(item))"
              :title="`计划盈亏比 ${calcRR(item).toFixed(2)}:1（止盈 ${item.take_profit?.toFixed(2)} / 止损 ${item.struct_stop?.toFixed(2)}）`"
            >
              ⚖ {{ calcRR(item).toFixed(1) }}:1
            </span>
            <span
              v-if="item.struct_stop"
              class="stop-chip"
              :title="`结构止损价 ${item.struct_stop.toFixed(2)}`"
            >
              🛑 {{ item.struct_stop.toFixed(2) }}<small v-if="item.close">(-{{ ((item.close - item.struct_stop) / item.close * 100).toFixed(1) }}%)</small>
            </span>
          </span>
        </div>
        <div class="row-fund" v-if="item.holder_chg_pct != null || item.roe_ann != null || item.roe != null || item.pb != null">
          <span
            v-if="item.holder_chg_pct != null"
            class="fund-chip"
            :class="item.holder_chg_pct < 0 ? 'fund-good' : 'fund-warn'"
            :title="`最新股东户数变动 (${item.gdhs_ann_date || ''})：负数代表筹码集中`"
          >户{{ item.holder_chg_pct > 0 ? '+' : '' }}{{ item.holder_chg_pct.toFixed(1) }}%</span>
          <span
            v-if="item.roe_ann != null || item.roe != null"
            class="fund-chip"
            :title="item.roe_ann != null ? `年化ROE ${item.roe_ann.toFixed(1)}% (报告期 ${item.yjbb_report_date || ''} 原始ROE ${item.roe?.toFixed(1) ?? '--'}%)` : `最新净资产收益率 ROE (${item.yjbb_ann_date || ''})`"
          >{{ item.roe_ann != null ? '年化ROE' : 'ROE' }} {{ (item.roe_ann ?? item.roe).toFixed(1) }}%</span>
          <span v-if="item.pb != null" class="fund-chip" :class="item.pb <= 2 ? 'fund-good' : ''" :title="`动态市净率 PB`">PB {{ item.pb.toFixed(1) }}</span>
        </div>
      </div>
      <div v-if="items.length === 0" class="empty-hint">暂无候选信号</div>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, nextTick } from 'vue'

const props = defineProps({
  items: { type: Array, default: () => [] },
  selectedIndex: { type: Number, default: 0 },
  activeTag: { type: String, default: 'ALL' },
  tagCounts: { type: Object, default: () => ({}) },
  favoritesOnly: { type: Boolean, default: false },
  favoritesCount: { type: Number, default: 0 },
})
defineEmits(['select', 'tag-change', 'toggle-favorites-only'])

const tagLabels = {
  ALL: '全部',
  LOW_VOL_VALUE: '💎 低波价值',
}
const tagHotkeys = { ALL: '按1', LOW_VOL_VALUE: '按2' }
const tagShort = {
  LOW_VOL_VALUE: '💎低波价值',
  PANIC_THROTTLE: '恐慌限速≤2',
  BREAKOUT: '突破', N_PULLBACK: 'N回踩', PULLBACK_MA20: '回踩', BOLL_SQUEEZE: '收口',
  DIV_BOTTOM: '底背离', LOW_LIQ: '低流·8折', TOP_SECTOR: '主线',
  HOLDER_CONC: '筹码集中',
  MAIN_INFLOW: '主力', INST_LHB: '龙虎', FAVORITE: '自选',
}

const listRef = ref(null)
const selectedEl = ref(null)

watch(() => props.selectedIndex, async () => {
  await nextTick()
  selectedEl.value?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
})

function pctClass(v) { return v > 0 ? 'up' : v < 0 ? 'down' : 'flat' }
function fmtPct(v) {
  if (v == null) return '-'
  return (v >= 0 ? '+' : '') + v.toFixed(2) + '%'
}
function calcRR(item) {
  const entry = Number(item?.close || 0)
  const stop = Number(item?.struct_stop || 0)
  const tp = Number(item?.take_profit || 0)
  if (entry <= 0 || stop <= 0 || tp <= 0 || entry <= stop || tp <= entry) return null
  return (tp - entry) / (entry - stop)
}
function rrCls(rr) {
  if (rr >= 2.0) return 'rr-high'
  if (rr >= 1.5) return 'rr-mid'
  return 'rr-low'
}
</script>

<style scoped>
.stock-list-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #0d1322;
  border-right: 1px solid rgba(148, 163, 184, 0.14);
}
.list-header {
  padding: 10px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.12);
}
.tag-tabs {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}
.tag-tabs button {
  padding: 5px 10px;
  border: 1px solid rgba(148, 163, 184, 0.18);
  border-radius: 6px;
  background: rgba(30, 41, 59, 0.5);
  color: #94a3b8;
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  transition: all 0.15s;
}
.tag-tabs button:hover { border-color: #475569; color: #e2e8f0; }
.tag-tabs button.active { background: rgba(56, 189, 248, 0.18); border-color: #38bdf8; color: #e0f2fe; }
.tag-tabs button small { color: #64748b; margin-left: 2px; }
.tag-tabs button.active small { color: #bae6fd; }
.portfolio-guard {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 7px;
  padding: 4px 7px;
  border-radius: 5px;
  background: rgba(15, 23, 42, 0.72);
  border: 1px solid rgba(56, 189, 248, 0.16);
  font-size: 10px;
  color: #94a3b8;
  cursor: help;
}
.portfolio-guard span { white-space: nowrap; }
.list-body {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.stock-row {
  padding: 10px 12px;
  cursor: pointer;
  border-radius: 8px;
  background: #141c2f;
  border: 1px solid rgba(148, 163, 184, 0.1);
  transition: all 0.14s ease;
}
.stock-row:hover { background: #1a2540; border-color: rgba(148, 163, 184, 0.25); }
.stock-row.selected {
  background: rgba(37, 99, 235, 0.16);
  border-color: #38bdf8;
  box-shadow: inset 3px 0 0 #38bdf8;
}
.stock-row.not-tradable { opacity: 0.55; }

.row-main { display: flex; justify-content: space-between; align-items: center; }
.stock-id { display: flex; align-items: baseline; gap: 6px; }
.symbol { font-size: 12px; color: #38bdf8; font-weight: 600; font-family: 'Cascadia Code', 'Fira Code', monospace; }
.name { font-size: 14px; font-weight: 700; color: #f1f5f9; max-width: 115px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stock-metrics { display: flex; gap: 8px; align-items: center; font-size: 12px; font-variant-numeric: tabular-nums; }
.pct.up { color: #f87171; font-weight: 700; }
.pct.down { color: #34d399; font-weight: 700; }
.pct.flat { color: #94a3b8; }
.vol-ratio { color: #94a3b8; font-size: 11px; }
.score { color: #fbbf24; font-weight: 700; background: rgba(251, 191, 36, 0.12); padding: 1px 6px; border-radius: 4px; }

.row-tags { display: flex; gap: 5px; margin-top: 7px; flex-wrap: wrap; align-items: center; }
.tag-chip {
  font-size: 10px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  background: rgba(51, 65, 85, 0.6);
  color: #cbd5e1;
}
.tag-low-vol-value {
  background: linear-gradient(135deg, rgba(16, 185, 129, 0.28), rgba(251, 191, 36, 0.22));
  border: 1px solid rgba(52, 211, 153, 0.6);
  color: #fef08a;
  font-weight: 700;
}
.tag-n-pullback { background: rgba(16, 185, 129, 0.16); color: #6ee7b7; }
.tag-div-bottom { background: rgba(245, 158, 11, 0.16); color: #fcd34d; }
.tag-top-sector { background: rgba(168, 85, 247, 0.18); color: #d8b4fe; }
.tag-low-liq { background: rgba(148, 163, 184, 0.16); color: #94a3b8; }
.tag-panic-throttle { background: rgba(239, 68, 68, 0.18); border: 1px solid rgba(248, 113, 113, 0.45); color: #fca5a5; }
.tag-inst-lhb { background: rgba(56, 189, 248, 0.16); color: #7dd3fc; }
.tag-holder-conc { background: rgba(20, 184, 166, 0.2); border: 1px solid rgba(45, 212, 191, 0.45); color: #5eead4; }
.row-fund { display: flex; gap: 5px; margin-top: 5px; flex-wrap: wrap; align-items: center; }
.fund-chip {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 3px;
  background: rgba(30, 41, 59, 0.85);
  color: #94a3b8;
  font-variant-numeric: tabular-nums;
}
.fund-good { background: rgba(20, 184, 166, 0.16); color: #5eead4; }
.fund-warn { background: rgba(245, 158, 11, 0.14); color: #fcd34d; }
.fav-star { font-size: 12px; }
.untradable-badge { font-size: 10px; }
.row-levels {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.rr-chip {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 3px;
  font-variant-numeric: tabular-nums;
}
.rr-high { background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.45); color: #6ee7b7; }
.rr-mid { background: rgba(56, 189, 248, 0.16); border: 1px solid rgba(56, 189, 248, 0.45); color: #7dd3fc; }
.rr-low { background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(251, 191, 36, 0.45); color: #fcd34d; }
.stop-chip {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 3px;
  background: rgba(239, 68, 68, 0.16);
  border: 1px solid rgba(239, 68, 68, 0.45);
  color: #fca5a5;
  font-variant-numeric: tabular-nums;
}
.stop-chip small { color: #f87171; margin-left: 2px; font-weight: 500; }
.empty-hint { padding: 40px 20px; color: #555; text-align: center; }
</style>
