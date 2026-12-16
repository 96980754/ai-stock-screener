<template>
  <div class="journal-panel">
    <div class="jp-header">
      <h3>交易计划 / 1R 仓位测算</h3>
      <span class="budget-pill" :class="usedRiskPct >= 4.0 ? 'warn' : ''">
        组合风险额度 {{ usedRiskPct.toFixed(1) }}% / 4.0%
      </span>
    </div>

    <div class="plan-form" v-if="showForm">
      <div class="form-row">
        <label>类型</label>
        <select v-model="form.plan_type">
          <option value="BUY_PLAN">买入计划</option>
          <option value="WATCH">观察</option>
          <option value="REVIEW">复盘</option>
        </select>
        <label class="inline-lbl" v-if="form.plan_type === 'BUY_PLAN'">单笔1R</label>
        <select v-if="form.plan_type === 'BUY_PLAN'" v-model.number="riskPerTradePct" class="short-sel">
          <option :value="0.8">0.8% (保守)</option>
          <option :value="1.0">1.0% (标准)</option>
          <option :value="1.2">1.2% (N字强股)</option>
        </select>
      </div>
      <div class="form-row" v-if="form.plan_type === 'BUY_PLAN'">
        <label>介入价</label>
        <input v-model.number="form.entry_price" type="number" step="0.01" placeholder="计划买入价" />
        <label class="inline-lbl">止损价</label>
        <input v-model.number="form.stop_loss_price" type="number" step="0.01" placeholder="结构止损价" />
        <label class="inline-lbl">目标价</label>
        <input v-model.number="form.target_price" type="number" step="0.01" placeholder="目标位" />
      </div>

      <div class="sizing-box" v-if="form.plan_type === 'BUY_PLAN' && sizing">
        <div class="sizing-grid">
          <div>
            <span class="s-lbl">有效止损(含1.2x缓冲)</span>
            <strong :class="sizing.invalid ? 'bad' : 'ok'">{{ sizing.effStopPct.toFixed(2) }}%</strong>
          </div>
          <div>
            <span class="s-lbl">建议仓位(上限{{ sizing.capPct }}%)</span>
            <strong class="ok">{{ sizing.posPct.toFixed(1) }}%</strong>
          </div>
          <div>
            <span class="s-lbl">占组合风险额度</span>
            <strong :class="sizing.budgetShare > 30 ? 'warn' : 'ok'">{{ sizing.budgetShare.toFixed(0) }}% ({{ riskPerTradePct }}R)</strong>
          </div>
          <div>
            <span class="s-lbl">盈亏比</span>
            <strong :class="riskReward >= 1.5 ? 'ok' : 'warn'">{{ riskReward ? riskReward.toFixed(2) : '-' }}</strong>
          </div>
        </div>
        <div class="sizing-warn" v-if="sizing.warnMsg">⚠ {{ sizing.warnMsg }}</div>
      </div>

      <div class="form-row">
        <label>逻辑/笔记</label>
        <textarea v-model="form.thesis" rows="2" placeholder="交易逻辑与止损依据..."></textarea>
      </div>
      <div class="form-actions">
        <button class="btn-save" @click="onSave">保存计划</button>
        <button class="btn-cancel" @click="showForm = false">取消</button>
      </div>
    </div>
    <button v-else class="btn-new" @click="initForm">+ 新建计划 / 算1R仓位</button>

    <div class="journal-list" v-if="journals.length">
      <div v-for="j in journals" :key="j.id" class="journal-item">
        <div class="j-head">
          <span class="j-type">{{ typeLabel[j.plan_type] || j.plan_type }}</span>
          <span class="j-date">{{ j.plan_date }}</span>
          <span class="j-status">{{ j.status }}</span>
        </div>
        <div class="j-prices" v-if="j.entry_price">
          入 {{ j.entry_price?.toFixed(2) }}
          <span v-if="j.stop_loss_price"> / 止 {{ j.stop_loss_price?.toFixed(2) }}</span>
          <span v-if="j.target_price"> / 目标 {{ j.target_price?.toFixed(2) }}</span>
          <span v-if="j.risk_reward_ratio" class="j-rr">盈亏比 {{ j.risk_reward_ratio?.toFixed(2) }}</span>
        </div>
        <div class="j-thesis" v-if="j.thesis">{{ j.thesis }}</div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { createJournal, getJournal } from '../api.js'

const props = defineProps({
  symbol: { type: String, default: '' },
  journals: { type: Array, default: () => [] },
  regime: { type: String, default: 'NEUTRAL' },
  lastClose: { type: Number, default: null },
  structStop: { type: Number, default: null },
  takeProfit: { type: Number, default: null },
  isLowLiq: { type: Boolean, default: false },
})
const emit = defineEmits(['saved'])

const showForm = ref(false)
const form = ref({})
const riskPerTradePct = ref(0.8)
const openPlansCount = ref(0)
const typeLabel = { BUY_PLAN: '买入计划', WATCH: '观察', REVIEW: '复盘' }

async function refreshOpenBudget() {
  try {
    const { data } = await getJournal({ status: 'PLANNED' })
    openPlansCount.value = (data.items || []).filter(x => x.plan_type === 'BUY_PLAN').length
  } catch { /* ok */ }
}
onMounted(refreshOpenBudget)

const usedRiskPct = computed(() => openPlansCount.value * 0.8)

function initForm() {
  const tmr = new Date()
  tmr.setDate(tmr.getDate() + 1)
  const fmtD = d => d.toISOString().slice(0, 10)
  const entry = props.lastClose ? Number(props.lastClose.toFixed(2)) : null
  const stop = props.structStop
    ? Number(props.structStop.toFixed(2))
    : (entry ? Number((entry * 0.94).toFixed(2)) : null)
  const target = props.takeProfit
    ? Number(props.takeProfit.toFixed(2))
    : (entry ? Number((entry * 1.12).toFixed(2)) : null)
  form.value = {
    symbol: props.symbol,
    plan_date: fmtD(tmr),
    plan_type: 'BUY_PLAN',
    entry_price: entry,
    stop_loss_price: stop,
    target_price: target,
    thesis: '',
  }
  showForm.value = true
}

const riskReward = computed(() => {
  const { entry_price, stop_loss_price, target_price } = form.value
  if (!entry_price || !stop_loss_price || !target_price) return null
  const risk = entry_price - stop_loss_price
  if (risk <= 0) return null
  return (target_price - entry_price) / risk
})

const sizing = computed(() => {
  const { entry_price, stop_loss_price } = form.value
  if (!entry_price || !stop_loss_price || stop_loss_price >= entry_price) return null
  const rawStopDist = (entry_price - stop_loss_price) / entry_price
  const effStopDist = rawStopDist * 1.2 // 20% A-share gap/slippage buffer
  const effStopPct = effStopDist * 100
  const regimeCap = props.regime === 'DEFENSE' ? 30 : (props.regime === 'OFFENSE' ? 55 : 60)
  const liqFactor = props.isLowLiq ? 0.8 : 1.0
  const rawPos = (riskPerTradePct.value / effStopPct) * 100 * liqFactor
  const posPct = Math.min(rawPos, regimeCap, 30)
  const budgetShare = (riskPerTradePct.value / 4.0) * 100

  let warnMsg = ''
  let invalid = false
  if (effStopPct < 2.5) {
    warnMsg = '有效止损 < 2.5%，结构止损过近，建议等更靠近支撑位再介入（不放大仓位）'
    invalid = true
  } else if (effStopPct > 9.0) {
    warnMsg = '有效止损 > 9.0%，风险距离过大，不建议进入买入清单'
    invalid = true
  } else if (props.isLowLiq) {
    warnMsg = '成交额在 1.0~1.5 亿区间（低流动性），建议仓位已自动打 8 折'
  }
  return { effStopPct, posPct, capPct: Math.min(regimeCap, 30), budgetShare, warnMsg, invalid }
})

async function onSave() {
  try {
    const payload = { ...form.value }
    if (!payload.entry_price) delete payload.entry_price
    if (!payload.stop_loss_price) delete payload.stop_loss_price
    if (!payload.target_price) delete payload.target_price
    await createJournal(payload)
    showForm.value = false
    await refreshOpenBudget()
    emit('saved')
  } catch (e) {
    alert('保存失败: ' + (e.response?.data?.detail || e.message))
  }
}
</script>

<style scoped>
.journal-panel {
  padding: 10px 14px;
  border-top: 1px solid #2a2a4a;
  color: #ccc;
  font-size: 12px;
  max-height: 290px;
  overflow-y: auto;
}
.jp-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
h3 { margin: 0; color: #ffd700; font-size: 13px; }
.budget-pill { font-size: 11px; padding: 2px 8px; border-radius: 10px; background: #1a2a3a; color: #66ddaa; }
.budget-pill.warn { background: #4a2020; color: #ff8888; }
.plan-form { display: flex; flex-direction: column; gap: 6px; }
.form-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.form-row label { width: 52px; color: #888; flex-shrink: 0; font-size: 11px; }
.form-row .inline-lbl { width: auto; margin-left: 6px; }
.form-row input, .form-row select, .form-row textarea {
  flex: 1; min-width: 72px; background: #1a1a3a; border: 1px solid #333; border-radius: 4px;
  color: #ddd; padding: 4px 8px; font-size: 12px;
}
.form-row .short-sel { max-width: 130px; }
.form-row textarea { resize: vertical; }
.sizing-box { background: #14142d; border: 1px solid #2a2a4a; border-radius: 6px; padding: 8px 10px; }
.sizing-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.s-lbl { display: block; font-size: 10px; color: #888; }
.ok { color: #22d3ee; }
.warn { color: #fbbf24; }
.bad { color: #f87171; }
.sizing-warn { margin-top: 6px; font-size: 11px; color: #fbbf24; }
.form-actions { display: flex; gap: 8px; margin-top: 4px; }
.btn-save { padding: 4px 16px; background: #3a6a3a; border: none; border-radius: 4px; color: #fff; cursor: pointer; }
.btn-cancel { padding: 4px 16px; background: #4a2a2a; border: none; border-radius: 4px; color: #fff; cursor: pointer; }
.btn-new { padding: 4px 12px; background: #2a2a4a; border: 1px solid #444; border-radius: 4px; color: #aaa; cursor: pointer; }
.btn-new:hover { background: #3a3a6a; color: #ffd700; }
.journal-list { margin-top: 8px; }
.journal-item { padding: 6px 8px; border-bottom: 1px solid #1a1a3a; }
.j-head { display: flex; gap: 8px; align-items: center; }
.j-type { font-weight: bold; color: #aad; }
.j-date { color: #666; }
.j-status { color: #888; margin-left: auto; }
.j-prices { color: #aaa; margin-top: 2px; }
.j-rr { margin-left: 10px; color: #ffd700; }
.j-thesis { color: #888; margin-top: 2px; font-style: italic; }
</style>
