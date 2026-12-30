<template>
  <div class="tracking-page">
    <!-- Top Section: T+1 Open Validation (Compact & Collapsible) -->
    <section class="panel">
      <div class="panel-head">
        <div class="head-left">
          <h2 class="toggle-title" @click="latestExpanded = !latestExpanded">
            <span class="caret">{{ latestExpanded ? '▾' : '▸' }}</span>
            🎯 次日开盘验证
          </h2>
          <span v-if="latest.signal_date" class="date-tag">{{ latest.signal_date }}</span>
          <div class="verdict-pills">
            <span class="pill pill-ok">🟢 买点 {{ latest.counts?.BUY_OK || 0 }}</span>
            <span class="pill pill-watch">🟡 观察 {{ latest.counts?.WATCH || 0 }}</span>
            <span class="pill pill-bad" v-if="(latest.counts?.SKIP_HIGH || 0) + (latest.counts?.SKIP_BROKEN || 0) > 0">
              🔴 放弃 {{ (latest.counts?.SKIP_HIGH || 0) + (latest.counts?.SKIP_BROKEN || 0) }}
            </span>
            <span v-if="latest.counts?.PENDING" class="pill pill-wait">⏳ 待开盘 {{ latest.counts.PENDING }}</span>
          </div>
        </div>
        <div class="head-actions">
          <button
            v-if="latest.items?.length"
            class="mini-btn"
            @click="latestOnlyBuyOk = !latestOnlyBuyOk; latestExpanded = true"
          >
            {{ latestOnlyBuyOk ? `展开全部(${latest.items.length})` : `只看买点(${latest.counts?.BUY_OK || 0})` }}
          </button>
          <button class="refresh-btn" :disabled="refreshing" @click="onRefreshOpen">
            {{ refreshing ? '刷新中...' : '🔄 刷新' }}
          </button>
        </div>
      </div>

      <div v-if="refreshMsg" class="info-banner">{{ refreshMsg }}</div>

      <template v-if="latestExpanded">
        <!-- Open Style Quick Filter Pills (compact) -->
        <div v-if="latest.items?.length && !latestOnlyBuyOk" class="style-filter-bar">
          <button
            v-for="sf in openStyleFilters"
            :key="sf.key"
            class="sf-pill"
            :class="{ active: openStyleFilter === sf.key }"
            @click="openStyleFilter = sf.key"
          >
            {{ sf.label }}
            <small class="num">({{ countLatestStyle(sf.key) }})</small>
          </button>
        </div>

        <div v-if="!filteredLatestItems.length" class="empty empty-sm">
          {{ latestOnlyBuyOk ? '暂无直接符合买点标的，可点击右上角“展开全部”查看观察项' : '当前筛选条件下暂无最新信号' }}
        </div>
        <template v-else>
          <!-- Desktop Table -->
          <div class="table-wrap desktop-only">
            <table class="data-table num">
              <thead>
                <tr>
                  <th>标的</th>
                  <th>策略</th>
                  <th>信号收盘</th>
                  <th>止损位 / 止盈位</th>
                  <th>次日开盘 (竞价%)</th>
                  <th>开盘形态</th>
                  <th>实时价</th>
                  <th>开盘1R风险</th>
                  <th>盈亏比</th>
                  <th>开盘判定</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in filteredLatestItems"
                  :key="row.trade_date + row.symbol"
                  class="click-row"
                  @click="$emit('inspect-symbol', row.symbol)"
                >
                  <td>
                    <div class="sym-cell">
                      <strong>{{ row.name }}</strong>
                      <span class="sym-code">{{ row.symbol?.split('.')[0] }}</span>
                    </div>
                  </td>
                  <td>
                    <span v-for="t in cleanTags(row.tags)" :key="t" class="tag-chip" :class="'tc-' + t.toLowerCase()">{{ tagName(t) }}</span>
                  </td>
                  <td>{{ fmtNum(row.close_at_signal) }}</td>
                  <td>
                    <div class="level-pair">
                      <span v-if="row.struct_stop != null" class="stop-price-pill">
                        🛑 {{ fmtNum(row.struct_stop) }}
                        <small v-if="row.close_at_signal">(-{{ ((row.close_at_signal - row.struct_stop) / row.close_at_signal * 100).toFixed(1) }}%)</small>
                      </span>
                      <span v-if="row.take_profit != null" class="tp-price-pill">
                        🎯 {{ fmtNum(row.take_profit) }}
                        <small v-if="row.close_at_signal">(+{{ ((row.take_profit - row.close_at_signal) / row.close_at_signal * 100).toFixed(1) }}%)</small>
                      </span>
                      <span v-if="row.struct_stop == null && row.take_profit == null" class="muted">--</span>
                    </div>
                  </td>
                  <td>
                    <template v-if="row.next_open != null">
                      <span>{{ fmtNum(row.next_open) }}</span>
                      <span class="sub-pct" :class="retCls(row.next_open_pct)">({{ fmtPct(row.next_open_pct) }})</span>
                    </template>
                    <span v-else class="muted">--</span>
                  </td>
                  <td>
                    <span class="style-badge" :class="styleCls(row.open_style)">
                      {{ styleIcon(row.open_style) }} {{ row.open_style_label || '待开盘' }}
                    </span>
                  </td>
                  <td>
                    <template v-if="row.live_price != null">
                      <span>{{ fmtNum(row.live_price) }}</span>
                      <span class="sub-pct" :class="retCls(row.live_pct)">({{ fmtPct(row.live_pct) }})</span>
                    </template>
                    <span v-else class="muted">--</span>
                  </td>
                  <td>
                    <span v-if="row.open_stop_dist_pct != null" :class="row.open_stop_dist_pct <= 0 ? 'neg' : ''">
                      {{ row.open_stop_dist_pct.toFixed(1) }}%
                    </span>
                    <span v-else class="muted">--</span>
                  </td>
                  <td>
                    <span
                      v-if="calcRowRR(row, true) != null"
                      class="rr-pill"
                      :class="rrCls(calcRowRR(row, true))"
                      :title="rrTitle(row, true)"
                    >
                      {{ fmtRR(calcRowRR(row, true)) }}
                    </span>
                    <span v-else class="muted">--</span>
                  </td>
                  <td>
                    <span class="v-badge" :class="verdictCls(row.open_verdict)" :title="row.open_verdict_reason">
                      {{ verdictLabel(row.open_verdict) }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Compact 2-Row Mobile Cards -->
          <div class="mobile-cards mobile-only">
            <div
              v-for="row in filteredLatestItems"
              :key="'m-' + row.trade_date + row.symbol"
              class="m-card m-card-compact"
              @click="$emit('inspect-symbol', row.symbol)"
            >
              <div class="mc-top">
                <div class="mc-title">
                  <strong>{{ row.name }}</strong>
                  <span class="sym-code">{{ row.symbol?.split('.')[0] }}</span>
                  <span class="style-badge" :class="styleCls(row.open_style)">
                    {{ styleIcon(row.open_style) }} {{ row.open_style_label || '待开盘' }}
                  </span>
                </div>
                <span class="v-badge" :class="verdictCls(row.open_verdict)">{{ verdictShort(row.open_verdict) }}</span>
              </div>
              <div class="mc-compact-line num">
                <span>
                  开 <strong :class="retCls(row.next_open_pct)">{{ fmtNum(row.next_open) }}</strong>
                  <small v-if="row.next_open_pct != null" :class="retCls(row.next_open_pct)">({{ fmtPct(row.next_open_pct) }})</small>
                </span>
                <span v-if="row.live_price != null">
                  现 <strong :class="retCls(row.live_pct)">{{ fmtNum(row.live_price) }}</strong>
                </span>
                <span v-if="row.struct_stop != null" class="stop-price-pill">🛑 {{ fmtNum(row.struct_stop) }}</span>
                <span v-if="row.take_profit != null" class="tp-price-pill">🎯 {{ fmtNum(row.take_profit) }}</span>
                <span v-if="calcRowRR(row, true) != null" class="rr-pill" :class="rrCls(calcRowRR(row, true))">
                  ⚖ {{ fmtRR(calcRowRR(row, true)) }}
                </span>
              </div>
            </div>
          </div>
        </template>
      </template>
    </section>

    <!-- Bottom Section: Categorized & Collapsible Historical Signal Ledger -->
    <section class="panel">
      <div class="panel-head">
        <div class="head-left">
          <h2>📊 历史信号追踪成绩单</h2>
          <div class="mode-tabs">
            <button class="m-tab" :class="{ active: historyMode === 'holding' }" @click="historyMode = 'holding'">
              🔥 持有跟踪中 ({{ summary.holding_count ?? 0 }})
            </button>
            <button class="m-tab" :class="{ active: historyMode === 'grouped' }" @click="historyMode = 'grouped'">
              📅 按日归档
            </button>
            <button class="m-tab" :class="{ active: historyMode === 'flat' }" @click="historyMode = 'flat'">
              📋 全部明细
            </button>
          </div>
        </div>

        <div class="filters">
          <input
            v-model="searchQuery"
            type="text"
            class="flt-input"
            placeholder="搜代码/名称..."
          />
          <select v-model.number="days" class="flt-sel" @change="loadData">
            <option :value="10">近 10 日</option>
            <option :value="20">近 20 日</option>
            <option :value="40">近 40 日</option>
          </select>
          <select v-model="tagFilter" class="flt-sel" @change="loadData">
            <option value="ALL">全部策略</option>
            <option value="LOW_VOL_VALUE">💎 低波价值</option>
            <option value="DIV_BOTTOM">底背离</option>
            <option value="N_PULLBACK">N字回踩</option>
          </select>
          <select v-model="verdictFilter" class="flt-sel" @change="loadData">
            <option value="BUY_OK">🟢 仅符合买点 (实盘口径)</option>
            <option value="ALL">全部判定 (含观察/放弃)</option>
            <option value="WATCH">🟡 仅谨慎观察</option>
            <option value="WATCH_EXPIRED">⏰ 仅观察超时</option>
            <option value="SKIP_HIGH">🔴 仅高开放弃</option>
            <option value="SKIP_BROKEN">🔴 仅破位放弃</option>
          </select>
        </div>
      </div>

      <!-- KPI Cards -->
      <div class="kpi-grid num">
        <div class="kpi-card">
          <span class="k">持有跟踪 / 已结案</span>
          <span class="v">{{ summary.holding_count ?? 0 }} <small class="muted">/ {{ summary.closed_count ?? 0 }} 笔</small></span>
        </div>
        <div class="kpi-card">
          <span class="k">T+1 胜率 / 均益</span>
          <span class="v" :class="retCls(summary.avg_ret_1d)">
            {{ fmtWr(summary.win_rate_1d) }} <small>({{ fmtPct(summary.avg_ret_1d) }})</small>
          </span>
        </div>
        <div class="kpi-card">
          <span class="k">T+3 胜率 / 均益</span>
          <span class="v" :class="retCls(summary.avg_ret_3d)">
            {{ fmtWr(summary.win_rate_3d) }} <small>({{ fmtPct(summary.avg_ret_3d) }})</small>
          </span>
        </div>
        <div class="kpi-card">
          <span class="k">实盘盈亏比 / 已结案均益</span>
          <span class="v">
            <span :class="rrCls(summary.closed_payoff)">{{ summary.closed_payoff != null ? Number(summary.closed_payoff).toFixed(2) + ':1' : '--' }}</span>
            <small :class="retCls(summary.closed_avg_ret)"> ({{ fmtPct(summary.closed_avg_ret) }})</small>
          </span>
        </div>
        <div class="kpi-card">
          <span class="k">达止盈率 / 达止损率</span>
          <span class="v">
            <span class="tp-txt">🎯 {{ summary.tp_hit_rate != null ? summary.tp_hit_rate.toFixed(1) + '%' : '--' }}</span>
            <small class="muted"> / </small>
            <span class="sl-txt">🛑 {{ summary.sl_hit_rate != null ? summary.sl_hit_rate.toFixed(1) + '%' : '--' }}</span>
          </span>
        </div>
      </div>

      <div v-if="loading" class="empty">加载追踪数据中...</div>
      <div v-else-if="!displayHistory.length" class="empty">暂无符合筛选条件的历史信号记录</div>

      <!-- Mode 1 & 2: Collapsible Day-by-Day Accordion -->
      <div v-else-if="historyMode !== 'flat'" class="accordion-list">
        <div class="acc-toolbar">
          <span class="muted">共 {{ groupedHistory.length }} 个信号日 · {{ displayHistory.length }} 笔（默认展开最近 2 日）</span>
          <div class="acc-actions">
            <button class="mini-btn" @click="expandAllDays">全部展开</button>
            <button class="mini-btn" @click="collapseAllDays">全部折叠</button>
          </div>
        </div>

        <div v-for="grp in groupedHistory" :key="grp.date" class="day-group">
          <div class="day-header" @click="toggleDay(grp.date)">
            <div class="dh-left">
              <span class="caret">{{ isDayOpen(grp.date) ? '▾' : '▸' }}</span>
              <strong class="dh-date num">{{ grp.date }}</strong>
              <span class="dh-cnt num">{{ grp.items.length }} 只</span>
              <span v-if="grp.buyOk > 0" class="pill pill-ok">🟢 {{ grp.buyOk }}买点</span>
              <span v-if="grp.tpCnt > 0" class="pill pill-tp">🎯 {{ grp.tpCnt }}止盈</span>
              <span v-if="grp.slCnt > 0" class="pill pill-bad">🛑 {{ grp.slCnt }}止损</span>
              <span v-if="grp.timeCnt > 0" class="pill pill-wait">⌛ {{ grp.timeCnt }}到期</span>
            </div>
            <div class="dh-stats num">
              <span v-if="grp.avg1 != null">
                T+1 <strong :class="retCls(grp.avg1)">{{ fmtPct(grp.avg1) }}</strong>
                <small class="muted">({{ grp.wr1 }}%)</small>
              </span>
              <span v-if="grp.avg3 != null">
                T+3 <strong :class="retCls(grp.avg3)">{{ fmtPct(grp.avg3) }}</strong>
              </span>
              <span v-if="grp.avg5 != null">
                T+5 <strong :class="retCls(grp.avg5)">{{ fmtPct(grp.avg5) }}</strong>
              </span>
              <span v-if="grp.avgSince != null">
                累计 <strong :class="retCls(grp.avgSince)">{{ fmtPct(grp.avgSince) }}</strong>
              </span>
            </div>
          </div>

          <div v-if="isDayOpen(grp.date)" class="day-body">
            <!-- Desktop Table inside Accordion -->
            <div class="table-wrap desktop-only">
              <table class="data-table num">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>策略</th>
                    <th>信号收盘</th>
                    <th>止损 / 止盈位</th>
                    <th>T+1 开盘</th>
                    <th>开盘形态</th>
                    <th>判定</th>
                    <th>T+1</th>
                    <th>T+3</th>
                    <th>T+5</th>
                    <th>浮动 / 锁定收益</th>
                    <th>止盈/止损触发日</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in grp.items"
                    :key="row.trade_date + '-' + row.symbol"
                    class="click-row"
                    :class="{ 'is-closed-row': row.is_closed }"
                    @click="$emit('inspect-symbol', row.symbol)"
                  >
                    <td>
                      <div class="sym-cell">
                        <strong>{{ row.name }}</strong>
                        <span class="sym-code">{{ row.symbol?.split('.')[0] }}</span>
                      </div>
                    </td>
                    <td>
                      <span v-for="t in cleanTags(row.tags)" :key="t" class="tag-chip" :class="'tc-' + t.toLowerCase()">{{ tagName(t) }}</span>
                    </td>
                    <td>{{ fmtNum(row.close_at_signal) }}</td>
                    <td>
                      <div class="level-pair">
                        <span v-if="row.struct_stop != null" class="stop-price-pill">🛑 {{ fmtNum(row.struct_stop) }}</span>
                        <span v-if="row.take_profit != null" class="tp-price-pill">🎯 {{ fmtNum(row.take_profit) }}</span>
                        <span
                          v-if="calcRowRR(row, true) != null"
                          class="rr-pill"
                          :class="rrCls(calcRowRR(row, true))"
                          :title="rrTitle(row, true)"
                        >⚖ {{ fmtRR(calcRowRR(row, true)) }}</span>
                        <span v-if="row.struct_stop == null && row.take_profit == null" class="muted">--</span>
                      </div>
                    </td>
                    <td>
                      <template v-if="row.next_open != null">
                        <span>{{ fmtNum(row.next_open) }}</span>
                        <span class="sub-pct" :class="retCls(row.next_open_pct)">({{ fmtPct(row.next_open_pct) }})</span>
                      </template>
                      <span v-else class="muted">待开盘</span>
                    </td>
                    <td>
                      <span class="style-badge" :class="styleCls(row.open_style)">
                        {{ styleIcon(row.open_style) }} {{ row.open_style_label || '待开盘' }}
                      </span>
                    </td>
                    <td>
                      <span class="v-badge" :class="verdictCls(row.open_verdict)">{{ verdictShort(row.open_verdict) }}</span>
                    </td>
                    <td :class="retCls(row.ret_1d)">{{ fmtPct(row.ret_1d) }}</td>
                    <td :class="retCls(row.ret_3d)">{{ fmtPct(row.ret_3d) }}</td>
                    <td :class="retCls(row.ret_5d)">{{ fmtPct(row.ret_5d) }}</td>
                    <td :class="retCls(row.ret_since_signal)">
                      {{ fmtPct(row.ret_since_signal) }}
                      <span v-if="row.is_closed" class="lock-tag" title="已达止盈/止损平仓，收益已锁定不再跟踪">已结案</span>
                    </td>
                    <td>
                      <span v-if="row.exit_status === 'TP_HIT'" class="exit-tp">
                        🎯 {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                      </span>
                      <span v-else-if="row.exit_status === 'BE_HIT'" class="exit-be">
                        🛡️ {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                      </span>
                      <span v-else-if="row.exit_status === 'SL_HIT'" class="exit-sl">
                        🛑 {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                      </span>
                      <span v-else-if="row.exit_status === 'SL_NEXT_OPEN'" class="exit-sl">
                        {{ row.exit_label }}
                      </span>
                      <span v-else-if="row.exit_status === 'TIME_EXIT'" class="exit-time">
                        ⌛ {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                      </span>
                      <span v-else-if="row.exit_status === 'SKIPPED'" class="muted">未触发</span>
                      <span v-else-if="row.exit_status === 'HOLDING'" :class="row.be_armed ? 'exit-be' : 'exit-hold'">
                        {{ row.be_armed ? `🛡️ 保本持有(止损${fmtNum(row.effective_stop)})` : '⏳ 持有中' }}
                      </span>
                      <span v-else class="muted">待开盘</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <!-- Mobile Cards inside Accordion -->
            <div class="mobile-cards mobile-only">
              <div
                v-for="row in grp.items"
                :key="'mh-' + row.trade_date + '-' + row.symbol"
                class="m-card"
                :class="{ 'is-closed-card': row.is_closed }"
                @click="$emit('inspect-symbol', row.symbol)"
              >
                <div class="mc-top">
                  <div class="mc-title">
                    <strong>{{ row.name }}</strong>
                    <span class="sym-code">{{ row.symbol?.split('.')[0] }}</span>
                    <span v-for="t in cleanTags(row.tags)" :key="t" class="tag-chip" :class="'tc-' + t.toLowerCase()">{{ tagName(t) }}</span>
                  </div>
                  <span class="v-badge" :class="verdictCls(row.open_verdict)">{{ verdictShort(row.open_verdict) }}</span>
                </div>
                <div class="mc-mid num">
                  <span class="style-badge" :class="styleCls(row.open_style)">
                    {{ styleIcon(row.open_style) }} {{ row.open_style_label || '待开盘' }}
                    <template v-if="row.next_open_pct != null"> {{ fmtPct(row.next_open_pct) }}</template>
                  </span>
                  <span v-if="row.struct_stop != null" class="stop-price-pill">
                    🛑 {{ fmtNum(row.struct_stop) }}
                  </span>
                  <span v-if="row.take_profit != null" class="tp-price-pill">
                    🎯 {{ fmtNum(row.take_profit) }}
                  </span>
                  <span v-if="calcRowRR(row, true) != null" class="rr-pill" :class="rrCls(calcRowRR(row, true))">
                    ⚖ {{ fmtRR(calcRowRR(row, true)) }}
                  </span>
                  <span v-if="row.exit_status === 'TP_HIT'" class="exit-tp">🎯 {{ row.exit_label }}</span>
                  <span v-else-if="row.exit_status === 'BE_HIT'" class="exit-be">🛡️ {{ row.exit_label }}</span>
                  <span v-else-if="row.exit_status === 'SL_HIT'" class="exit-sl">🛑 {{ row.exit_label }}</span>
                  <span v-else-if="row.exit_status === 'SL_NEXT_OPEN'" class="exit-sl">{{ row.exit_label }}</span>
                  <span v-else-if="row.exit_status === 'TIME_EXIT'" class="exit-time">⌛ {{ row.exit_label }}</span>
                  <span v-else-if="row.exit_status === 'HOLDING'" :class="row.be_armed ? 'exit-be' : 'exit-hold'">
                    {{ row.be_armed ? `🛡️ 保本${fmtNum(row.effective_stop)}` : '⏳ 持有中' }}
                  </span>
                </div>
                <div class="mc-ret-grid num">
                  <div class="mc-cell">
                    <span class="k">T+1</span>
                    <span class="v" :class="retCls(row.ret_1d)">{{ fmtPct(row.ret_1d) }}</span>
                  </div>
                  <div class="mc-cell">
                    <span class="k">T+3</span>
                    <span class="v" :class="retCls(row.ret_3d)">{{ fmtPct(row.ret_3d) }}</span>
                  </div>
                  <div class="mc-cell">
                    <span class="k">T+5</span>
                    <span class="v" :class="retCls(row.ret_5d)">{{ fmtPct(row.ret_5d) }}</span>
                  </div>
                  <div class="mc-cell">
                    <span class="k">{{ row.is_closed ? '结案收益' : '自侦测' }}</span>
                    <span class="v" :class="retCls(row.ret_since_signal)">{{ fmtPct(row.ret_since_signal) }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Mode 3: Flat Full Table (for desktop power users) -->
      <div v-else class="table-wrap">
        <table class="data-table num">
          <thead>
            <tr>
              <th>信号日</th>
              <th>标的</th>
              <th>策略</th>
              <th>信号收盘</th>
              <th>止损 / 止盈位</th>
              <th>T+1 开盘</th>
              <th>开盘形态</th>
              <th>开盘判定</th>
              <th>T+1</th>
              <th>T+3</th>
              <th>T+5</th>
              <th>自侦测涨幅</th>
              <th>止盈/止损触发日</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in displayHistory"
              :key="'flat-' + row.trade_date + '-' + row.symbol"
              class="click-row"
              @click="$emit('inspect-symbol', row.symbol)"
            >
              <td class="muted">{{ row.trade_date }}</td>
              <td>
                <div class="sym-cell">
                  <strong>{{ row.name }}</strong>
                  <span class="sym-code">{{ row.symbol?.split('.')[0] }}</span>
                </div>
              </td>
              <td>
                <span v-for="t in cleanTags(row.tags)" :key="t" class="tag-chip" :class="'tc-' + t.toLowerCase()">{{ tagName(t) }}</span>
              </td>
              <td>{{ fmtNum(row.close_at_signal) }}</td>
              <td>
                <div class="level-pair">
                  <span v-if="row.struct_stop != null" class="stop-price-pill">🛑 {{ fmtNum(row.struct_stop) }}</span>
                  <span v-if="row.take_profit != null" class="tp-price-pill">🎯 {{ fmtNum(row.take_profit) }}</span>
                  <span
                    v-if="calcRowRR(row, true) != null"
                    class="rr-pill"
                    :class="rrCls(calcRowRR(row, true))"
                    :title="rrTitle(row, true)"
                  >⚖ {{ fmtRR(calcRowRR(row, true)) }}</span>
                  <span v-if="row.struct_stop == null && row.take_profit == null" class="muted">--</span>
                </div>
              </td>
              <td>
                <template v-if="row.next_open != null">
                  <span>{{ fmtNum(row.next_open) }}</span>
                  <span class="sub-pct" :class="retCls(row.next_open_pct)">({{ fmtPct(row.next_open_pct) }})</span>
                </template>
                <span v-else class="muted">待开盘</span>
              </td>
              <td>
                <span class="style-badge" :class="styleCls(row.open_style)">
                  {{ styleIcon(row.open_style) }} {{ row.open_style_label || '待开盘' }}
                </span>
              </td>
              <td>
                <span class="v-badge" :class="verdictCls(row.open_verdict)">{{ verdictShort(row.open_verdict) }}</span>
              </td>
              <td :class="retCls(row.ret_1d)">{{ fmtPct(row.ret_1d) }}</td>
              <td :class="retCls(row.ret_3d)">{{ fmtPct(row.ret_3d) }}</td>
              <td :class="retCls(row.ret_5d)">{{ fmtPct(row.ret_5d) }}</td>
              <td :class="retCls(row.ret_since_signal)">{{ fmtPct(row.ret_since_signal) }}</td>
              <td>
                <span v-if="row.exit_status === 'TP_HIT'" class="exit-tp">
                  🎯 {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                </span>
                <span v-else-if="row.exit_status === 'BE_HIT'" class="exit-be">
                  🛡️ {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                </span>
                <span v-else-if="row.exit_status === 'SL_HIT'" class="exit-sl">
                  🛑 {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                </span>
                <span v-else-if="row.exit_status === 'SL_NEXT_OPEN'" class="exit-sl">{{ row.exit_label }}</span>
                <span v-else-if="row.exit_status === 'TIME_EXIT'" class="exit-time">
                  ⌛ {{ row.exit_label }}<small v-if="row.exit_ret != null"> ({{ fmtPct(row.exit_ret) }})</small>
                </span>
                <span v-else-if="row.exit_status === 'SKIPPED'" class="muted">未触发</span>
                <span v-else-if="row.exit_status === 'HOLDING'" :class="row.be_armed ? 'exit-be' : 'exit-hold'">
                  {{ row.be_armed ? `🛡️ 保本持有(${fmtNum(row.effective_stop)})` : '⏳ 持有中' }}
                </span>
                <span v-else class="muted">待开盘</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getTrackingOverview, refreshTrackingOpen } from '../api.js'

const emit = defineEmits(['inspect-symbol', 'buy-ok-change'])

const days = ref(20)
const tagFilter = ref('ALL')
const verdictFilter = ref('BUY_OK')
const openStyleFilter = ref('ALL')
const latestExpanded = ref(true)
const latestOnlyBuyOk = ref(false)
const historyMode = ref('grouped') // 'holding' | 'grouped' | 'flat'
const searchQuery = ref('')
const expandedDays = ref({})

const loading = ref(false)
const refreshing = ref(false)
const refreshMsg = ref('')

const latest = ref({ signal_date: null, counts: {}, items: [] })
const summary = ref({})
const history = ref([])

const openStyleFilters = [
  { key: 'ALL', label: '全部形态' },
  { key: 'MILD_DIP', label: '💧 微幅低开' },
  { key: 'FLAT', label: '➖ 平开' },
  { key: 'MILD_UP', label: '📈 微幅高开' },
  { key: 'OTHER', label: '其他偏离' },
]

function countLatestStyle(key) {
  const list = latest.value.items || []
  if (key === 'ALL') return list.length
  if (key === 'OTHER') {
    return list.filter((x) => !['MILD_DIP', 'FLAT', 'MILD_UP'].includes(x.open_style)).length
  }
  return list.filter((x) => x.open_style === key).length
}

const filteredLatestItems = computed(() => {
  let list = latest.value.items || []
  if (latestOnlyBuyOk.value) {
    return list.filter((x) => x.open_verdict === 'BUY_OK')
  }
  if (openStyleFilter.value === 'ALL') return list
  if (openStyleFilter.value === 'OTHER') {
    return list.filter((x) => !['MILD_DIP', 'FLAT', 'MILD_UP'].includes(x.open_style))
  }
  return list.filter((x) => x.open_style === openStyleFilter.value)
})

const displayHistory = computed(() => {
  let list = history.value || []
  const q = searchQuery.value.trim().toLowerCase()
  if (q) {
    list = list.filter(
      (x) =>
        (x.symbol || '').toLowerCase().includes(q) ||
        (x.name || '').toLowerCase().includes(q),
    )
  }
  if (historyMode.value === 'holding') {
    list = list.filter((x) => !x.is_closed)
  }
  return list
})

const groupedHistory = computed(() => {
  const map = new Map()
  for (const item of displayHistory.value) {
    const d = item.trade_date
    if (!map.has(d)) map.set(d, [])
    map.get(d).push(item)
  }
  const groups = []
  for (const [date, items] of map.entries()) {
    const avgOf = (key) => {
      const vals = items.map((x) => x[key]).filter((v) => v != null)
      return vals.length ? Number((vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(2)) : null
    }
    const r1s = items.map((x) => x.ret_1d).filter((v) => v != null)
    const wr1 = r1s.length ? Math.round((r1s.filter((v) => v > 0).length / r1s.length) * 100) : null
    groups.push({
      date,
      items,
      buyOk: items.filter((x) => x.open_verdict === 'BUY_OK').length,
      tpCnt: items.filter((x) => x.exit_status === 'TP_HIT').length,
      slCnt: items.filter((x) => x.exit_status === 'SL_HIT').length,
      timeCnt: items.filter((x) => x.exit_status === 'TIME_EXIT').length,
      avg1: avgOf('ret_1d'),
      wr1,
      avg3: avgOf('ret_3d'),
      avg5: avgOf('ret_5d'),
      avgSince: avgOf('ret_since_signal'),
    })
  }
  return groups
})

function initDefaultExpanded() {
  const dates = [...new Set((history.value || []).map((x) => x.trade_date))]
  const next = {}
  const latestSig = latest.value.signal_date
  dates.forEach((d, idx) => {
    // Avoid duplicating latest signal day that's already shown in the top panel; expand the previous day instead
    if (d === latestSig) {
      next[d] = false
    } else {
      next[d] = idx <= 1
    }
  })
  expandedDays.value = next
}

function isDayOpen(date) {
  return Boolean(expandedDays.value[date])
}

function toggleDay(date) {
  expandedDays.value = { ...expandedDays.value, [date]: !expandedDays.value[date] }
}

function expandAllDays() {
  const next = {}
  for (const g of groupedHistory.value) next[g.date] = true
  expandedDays.value = next
}

function collapseAllDays() {
  const next = {}
  for (const g of groupedHistory.value) next[g.date] = false
  expandedDays.value = next
}

async function loadData() {
  loading.value = true
  try {
    const { data } = await getTrackingOverview({
      days: days.value,
      tag: tagFilter.value,
      verdict: verdictFilter.value,
    })
    latest.value = data.latest_validation || { signal_date: null, counts: {}, items: [] }
    summary.value = data.summary || {}
    history.value = data.history || []
    const buyOkCnt = latest.value.counts?.BUY_OK || 0
    emit('buy-ok-change', buyOkCnt)
    initDefaultExpanded()
  } finally {
    loading.value = false
  }
}

async function onRefreshOpen() {
  refreshing.value = true
  refreshMsg.value = ''
  try {
    const { data } = await refreshTrackingOpen()
    if (data.latest_validation) {
      latest.value = data.latest_validation
      emit('buy-ok-change', latest.value.counts?.BUY_OK || 0)
    }
    const upd = data.refresh?.updated || 0
    refreshMsg.value = upd > 0
      ? `✅ 已刷新 ${upd} 只标的的次日开盘价与开盘形态`
      : 'ℹ️ 尚未到次日开盘（或最新信号日即为今日收盘），次日 09:26 后自动核验'
    await loadData()
  } catch {
    refreshMsg.value = '⚠️ 实时行情刷新失败，请稍后重试'
  } finally {
    refreshing.value = false
  }
}

function cleanTags(tags) {
  return (tags || []).filter((t) => t === 'LOW_VOL_VALUE' || t === 'DIV_BOTTOM' || t === 'N_PULLBACK' || t === 'BREAKOUT')
}

function tagName(t) {
  if (t === 'LOW_VOL_VALUE') return '💎 低波价值'
  if (t === 'DIV_BOTTOM') return '底背离'
  if (t === 'N_PULLBACK') return 'N字回踩'
  if (t === 'BREAKOUT') return '突破'
  return t
}

function styleIcon(st) {
  if (st === 'MILD_DIP') return '💧'
  if (st === 'FLAT') return '➖'
  if (st === 'MILD_UP') return '📈'
  if (st === 'DEEP_DIP') return '⬇️'
  if (st === 'MID_UP' || st === 'HIGH_UP') return '🚀'
  return '⏳'
}

function styleCls(st) {
  if (st === 'MILD_DIP') return 'st-dip'
  if (st === 'FLAT') return 'st-flat'
  if (st === 'MILD_UP') return 'st-up'
  if (st === 'DEEP_DIP' || st === 'HIGH_UP') return 'st-extreme'
  if (st === 'MID_UP') return 'st-mid'
  return 'st-wait'
}

function verdictLabel(v) {
  if (v === 'BUY_OK') return '🟢 符合买点'
  if (v === 'WATCH') return '🟡 谨慎观察'
  if (v === 'WATCH_EXPIRED') return '⏰ 观察超时'
  if (v === 'SKIP_HIGH') return '🔴 高开放弃'
  if (v === 'SKIP_BROKEN') return '🔴 破位放弃'
  return '⏳ 待开盘'
}

function verdictShort(v) {
  if (v === 'BUY_OK') return '🟢 买点'
  if (v === 'WATCH') return '🟡 观察'
  if (v === 'WATCH_EXPIRED') return '⏰ 超时'
  if (v === 'SKIP_HIGH') return '🔴 高开'
  if (v === 'SKIP_BROKEN') return '🔴 破位'
  return '⏳ 待开'
}

function verdictCls(v) {
  if (v === 'BUY_OK') return 'vb-ok'
  if (v === 'WATCH') return 'vb-watch'
  if (v === 'WATCH_EXPIRED' || v === 'SKIP_HIGH' || v === 'SKIP_BROKEN') return 'vb-bad'
  return 'vb-wait'
}

function fmtNum(v) { return v != null ? Number(v).toFixed(2) : '--' }
function fmtPct(v) {
  if (v == null) return '--'
  const n = Number(v)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}
function fmtWr(v) { return v != null ? `${Number(v).toFixed(1)}%` : '--' }
function retCls(v) {
  if (v == null) return ''
  return Number(v) > 0 ? 'pos' : Number(v) < 0 ? 'neg' : ''
}
function calcRowRR(row, preferOpen = false) {
  const refPx = Number((preferOpen && row.next_open) ? row.next_open : (row.close_at_signal || 0))
  const stop = Number(row.struct_stop || 0)
  const tp = Number(row.take_profit || 0)
  if (refPx <= 0 || stop <= 0 || tp <= 0) return null
  const risk = refPx - stop
  const reward = tp - refPx
  if (risk <= 0 || reward <= 0) return 0
  return reward / risk
}
function fmtRR(v) {
  if (v == null) return '--'
  if (v <= 0) return '失效'
  return `${v.toFixed(1)}:1`
}
function rrCls(v) {
  if (v == null) return 'muted'
  const n = Number(v)
  if (n >= 2.0) return 'rr-great'
  if (n >= 1.5) return 'rr-ok'
  if (n >= 1.0) return 'rr-mid'
  return 'rr-bad'
}
function rrTitle(row, preferOpen = false) {
  const usedOpen = !!(preferOpen && row.next_open)
  const refPx = Number(usedOpen ? row.next_open : (row.close_at_signal || 0))
  const stop = Number(row.struct_stop || 0)
  const tp = Number(row.take_profit || 0)
  if (refPx <= 0 || stop <= 0 || tp <= 0) return ''
  const upPct = ((tp - refPx) / refPx * 100).toFixed(1)
  const dnPct = ((refPx - stop) / refPx * 100).toFixed(1)
  return `按${usedOpen ? '次日开盘价' : '信号收盘价'}(${refPx.toFixed(2)})计算：目标 +${upPct}% ÷ 止损 -${dnPct}%`
}

onMounted(loadData)
</script>

<style scoped>
.tracking-page {
  flex: 1;
  overflow-y: auto;
  padding: 14px 18px 28px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  background: #090d16;
  color: #e2e8f0;
}

.panel {
  background: #111827;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 10px;
  padding: 14px 16px;
}

.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.head-left h2 {
  font-size: 15px;
  font-weight: 800;
  color: #f8fafc;
}
.toggle-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  user-select: none;
}
.head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.empty-sm { padding: 14px; font-size: 12px; }
.m-card-compact { padding: 8px 10px; gap: 6px; }
.mc-compact-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #cbd5e1;
}

.date-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 5px;
  background: rgba(56, 189, 248, 0.14);
  color: #38bdf8;
  border: 1px solid rgba(56, 189, 248, 0.35);
}

.verdict-pills {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.pill {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 5px;
  font-weight: 700;
}
.pill-ok { background: rgba(16, 185, 129, 0.15); color: #34d399; }
.pill-tp { background: rgba(239, 68, 68, 0.14); color: #fca5a5; border: 1px solid rgba(248, 113, 113, 0.35); }
.pill-watch { background: rgba(245, 158, 11, 0.15); color: #fbbf24; }
.pill-bad { background: rgba(239, 68, 68, 0.15); color: #f87171; }
.pill-wait { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; }

.refresh-btn {
  padding: 6px 12px;
  border-radius: 7px;
  border: 1px solid rgba(56, 189, 248, 0.55);
  background: rgba(56, 189, 248, 0.14);
  color: #e0f2fe;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.refresh-btn:hover { background: rgba(56, 189, 248, 0.24); }
.refresh-btn:disabled { opacity: 0.6; cursor: not-allowed; }

.style-filter-bar {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.sf-pill {
  padding: 4px 10px;
  border-radius: 99px;
  border: 1px solid rgba(148, 163, 184, 0.18);
  background: rgba(30, 41, 59, 0.5);
  color: #94a3b8;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.sf-pill.active {
  background: rgba(56, 189, 248, 0.2);
  border-color: #38bdf8;
  color: #e0f2fe;
}

.mode-tabs {
  display: inline-flex;
  gap: 4px;
  background: #0b101d;
  padding: 3px;
  border-radius: 7px;
  border: 1px solid rgba(148, 163, 184, 0.15);
}
.m-tab {
  padding: 4px 10px;
  border-radius: 5px;
  border: none;
  background: transparent;
  color: #94a3b8;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.m-tab.active {
  background: #2563eb;
  color: #fff;
}

.info-banner {
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: 6px;
  background: rgba(56, 189, 248, 0.1);
  border: 1px solid rgba(56, 189, 248, 0.28);
  font-size: 12px;
  color: #bae6fd;
}

.filters {
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
}

.flt-input, .flt-sel {
  background: #0b101d;
  color: #e2e8f0;
  border: 1px solid rgba(148, 163, 184, 0.22);
  border-radius: 6px;
  padding: 5px 9px;
  font-size: 12px;
  outline: none;
}
.flt-input { width: 130px; }
.flt-input:focus, .flt-sel:focus { border-color: #38bdf8; }

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 8px;
  margin-bottom: 12px;
}

.kpi-card {
  background: #0d1322;
  border: 1px solid rgba(148, 163, 184, 0.12);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kpi-card .k { font-size: 11px; color: #94a3b8; }
.kpi-card .v { font-size: 16px; font-weight: 800; }

/* Accordion Grouping */
.acc-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12px;
}
.acc-actions { display: flex; gap: 6px; }
.mini-btn {
  padding: 3px 9px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.2);
  background: rgba(30, 41, 59, 0.6);
  color: #cbd5e1;
  font-size: 11px;
  cursor: pointer;
}
.mini-btn:hover { border-color: #38bdf8; color: #fff; }

.accordion-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.day-group {
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 8px;
  background: #0d1322;
  overflow: hidden;
}

.day-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 13px;
  background: rgba(30, 41, 59, 0.45);
  cursor: pointer;
  user-select: none;
  transition: background 0.14s;
}
.day-header:hover { background: rgba(30, 41, 59, 0.78); }

.dh-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.caret { color: #38bdf8; font-size: 13px; width: 12px; }
.dh-date { font-size: 13px; color: #f1f5f9; }
.dh-cnt { font-size: 11px; color: #94a3b8; }
.dh-stats {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: #94a3b8;
  flex-wrap: wrap;
}

.day-body {
  padding: 8px 10px 10px;
  border-top: 1px solid rgba(148, 163, 184, 0.1);
}

/* Tables */
.table-wrap { overflow-x: auto; }

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.data-table th {
  text-align: left;
  padding: 7px 8px;
  color: #94a3b8;
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
  font-weight: 600;
  white-space: nowrap;
}
.data-table td {
  padding: 8px 8px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.08);
  white-space: nowrap;
}

.click-row { cursor: pointer; }
.click-row:hover { background: rgba(56, 189, 248, 0.08); }

.sym-cell { display: flex; align-items: baseline; gap: 6px; }
.sym-code { font-size: 11px; color: #38bdf8; font-family: monospace; }

.tag-chip {
  display: inline-block;
  padding: 1px 6px;
  margin-right: 4px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 700;
}
.tc-low_vol_value {
  background: linear-gradient(135deg, rgba(16, 185, 129, 0.28), rgba(251, 191, 36, 0.22));
  border: 1px solid rgba(52, 211, 153, 0.55);
  color: #fef08a;
}
.tc-div_bottom { background: rgba(245, 158, 11, 0.16); color: #fcd34d; }
.tc-n_pullback { background: rgba(16, 185, 129, 0.16); color: #6ee7b7; }
.tc-breakout { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }

/* Open Style Sub-Badges */
.style-badge {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 99px;
  font-size: 11px;
  font-weight: 700;
}
.st-dip { background: rgba(14, 165, 233, 0.18); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.4); }
.st-flat { background: rgba(148, 163, 184, 0.16); color: #e2e8f0; border: 1px solid rgba(148, 163, 184, 0.32); }
.st-up { background: rgba(249, 115, 22, 0.18); color: #fdba74; border: 1px solid rgba(251, 146, 60, 0.4); }
.st-mid { background: rgba(245, 158, 11, 0.16); color: #fcd34d; }
.st-extreme { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }
.st-wait { background: rgba(100, 116, 139, 0.16); color: #94a3b8; }

.sub-pct { margin-left: 4px; font-size: 11px; }

.v-badge {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 700;
}
.vb-ok { background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35); }
.vb-watch { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35); }
.vb-bad { background: rgba(239, 68, 68, 0.16); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.35); }
.vb-wait { background: rgba(148, 163, 184, 0.14); color: #cbd5e1; }

.stop-price-pill {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(220, 38, 38, 0.18);
  border: 1px solid rgba(239, 68, 68, 0.5);
  color: #fecaca;
  font-weight: 700;
  font-size: 11px;
}
.stop-price-pill small { color: #f87171; font-weight: 500; margin-left: 2px; }
.tp-price-pill {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(16, 185, 129, 0.16);
  border: 1px solid rgba(52, 211, 153, 0.45);
  color: #a7f3d0;
  font-weight: 700;
  font-size: 11px;
}
.tp-price-pill small { color: #6ee7b7; font-weight: 500; margin-left: 2px; }
.rr-pill {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.rr-great { background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.45); color: #6ee7b7; }
.rr-ok { background: rgba(56, 189, 248, 0.16); border: 1px solid rgba(56, 189, 248, 0.45); color: #7dd3fc; }
.rr-mid { background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(251, 191, 36, 0.45); color: #fcd34d; }
.rr-bad { background: rgba(239, 68, 68, 0.16); border: 1px solid rgba(239, 68, 68, 0.45); color: #fca5a5; }
.level-pair { display: inline-flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.tp-txt { color: #f87171; }
.sl-txt { color: #34d399; }
.exit-tp {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(239, 68, 68, 0.16);
  border: 1px solid rgba(248, 113, 113, 0.45);
  color: #fecaca;
  font-weight: 700;
  font-size: 11px;
}
.exit-be {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(245, 158, 11, 0.16);
  border: 1px solid rgba(251, 191, 36, 0.45);
  color: #fde68a;
  font-weight: 700;
  font-size: 11px;
}
.exit-sl {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(16, 185, 129, 0.14);
  border: 1px solid rgba(52, 211, 153, 0.4);
  color: #6ee7b7;
  font-weight: 700;
  font-size: 11px;
}
.exit-time {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(56, 189, 248, 0.14);
  border: 1px solid rgba(56, 189, 248, 0.4);
  color: #bae6fd;
  font-weight: 700;
  font-size: 11px;
}
.exit-hold { color: #94a3b8; font-size: 11px; }
.is-closed-row { opacity: 0.68; }
.is-closed-card { opacity: 0.72; border-style: dashed; }
.lock-tag {
  display: inline-block;
  margin-left: 4px;
  padding: 0 4px;
  border-radius: 3px;
  font-size: 10px;
  font-weight: 600;
  background: rgba(148, 163, 184, 0.16);
  color: #94a3b8;
}
.stop-hit { color: #f87171; font-weight: 700; font-size: 11px; }
.stop-ok { color: #34d399; font-size: 11px; }

.num { font-variant-numeric: tabular-nums; }
.pos { color: #f87171; font-weight: 700; }
.neg { color: #34d399; font-weight: 700; }
.muted { color: #64748b; }
.empty { padding: 26px; text-align: center; color: #64748b; }

/* Mobile Card Layout */
.mobile-cards {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

/* Must come AFTER .mobile-cards so desktop never renders duplicate mobile cards */
.mobile-only {
  display: none !important;
}

.m-card {
  background: #141c2f;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 9px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  cursor: pointer;
}
.m-card:active { background: #1e293b; }

.mc-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}
.mc-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 14px;
}
.mc-mid {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}
.mc-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid rgba(148, 163, 184, 0.1);
}
.mc-ret-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid rgba(148, 163, 184, 0.1);
}
.mc-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.mc-cell .k { font-size: 10px; color: #64748b; }
.mc-cell .v { font-size: 12px; font-weight: 700; }

@media (max-width: 960px) {
  .kpi-grid { grid-template-columns: repeat(2, 1fr); }
}

@media (max-width: 768px) {
  .tracking-page {
    padding: 10px 10px calc(72px + env(safe-area-inset-bottom, 0px));
    gap: 10px;
  }
  .panel { padding: 11px 11px; }
  .desktop-only { display: none !important; }
  .mobile-only { display: flex !important; }
  .flt-input { width: 100%; }
  .filters { width: 100%; }
  .flt-sel { flex: 1; }
  .day-header { padding: 9px 10px; }
  .dh-stats { gap: 8px; font-size: 11px; }
}
</style>
