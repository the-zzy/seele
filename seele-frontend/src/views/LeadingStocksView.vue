<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { stockDailyApi, tradeCalendarApi } from '@/api/stock'
import PageHero from '@/components/common/PageHero.vue'
import BasePagination from '@/components/common/BasePagination.vue'
import { formatAmount, formatPctChg, formatTurnover } from '@/utils/formatters'

const router = useRouter()
const route = useRoute()
const queryDate = ref(String(route.query.trade_date || ''))
const keyword = ref('')
const minBoards = ref(1)
const exclusions = ref({ st: true, cyb: true, kcb: true, bse: true })
const data = ref(null)
const loading = ref(false)
const error = ref('')
const plan = ref(null)
const planLoading = ref(false)
const planError = ref('')
const pageNum = ref(1)
const pageSize = ref(10)
let requestSequence = 0
let planSequence = 0

const ranked = computed(() => {
  const list = [...(data.value?.limit_up_list || [])]
  list.sort((a, b) =>
    (Number(b.streak) || 1) - (Number(a.streak) || 1) ||
    (Number(a.streak_days) || 1) - (Number(b.streak_days) || 1) ||
    (Number(b.amount) || 0) - (Number(a.amount) || 0) ||
    (Number(b.turnover) || 0) - (Number(a.turnover) || 0) ||
    a.symbol.localeCompare(b.symbol)
  )
  return list.map((item, index) => ({ ...item, rank: index + 1 }))
})

const visible = computed(() => {
  const term = keyword.value.trim().toLowerCase()
  return ranked.value.filter(item =>
    (Number(item.streak) || 1) >= minBoards.value &&
    (!term || item.symbol.toLowerCase().includes(term) || (item.name || '').toLowerCase().includes(term))
  )
})
const leaders = computed(() => visible.value.slice(0, 3))
const paged = computed(() => {
  const start = (pageNum.value - 1) * pageSize.value
  return visible.value.slice(start, start + pageSize.value)
})
const maxBoards = computed(() => ranked.value[0]?.streak || 0)

function boardLabel (item) {
  const boards = Number(item.streak) || 1
  const days = Number(item.streak_days) || boards
  return days === 1 && boards === 1 ? '首板' : `${days}天${boards}板`
}

function formatPrice (value) {
  return value == null ? '—' : Number(value).toFixed(2)
}

async function loadStocks () {
  if (!queryDate.value) return
  const currentRequest = ++requestSequence
  loading.value = true
  error.value = ''
  pageNum.value = 1
  try {
    const result = await stockDailyApi.getLimitStocks(queryDate.value, {
      exclude_st: exclusions.value.st,
      exclude_cyb: exclusions.value.cyb,
      exclude_kcb: exclusions.value.kcb,
      exclude_bse: exclusions.value.bse
    })
    if (currentRequest === requestSequence) data.value = result
  } catch {
    if (currentRequest === requestSequence) {
      data.value = null
      error.value = '龙头股数据加载失败，请重试'
    }
  } finally {
    if (currentRequest === requestSequence) loading.value = false
  }
}

async function loadPlan () {
  if (!queryDate.value) return
  const currentRequest = ++planSequence
  planLoading.value = true
  planError.value = ''
  try {
    const result = await stockDailyApi.getLeaderOpenPlan(queryDate.value, {
      max_candidates: 3,
      exclude_cyb: exclusions.value.cyb,
      exclude_kcb: exclusions.value.kcb,
      exclude_bse: exclusions.value.bse
    })
    if (currentRequest === planSequence) plan.value = result
  } catch {
    if (currentRequest === planSequence) {
      plan.value = null
      planError.value = '开盘战法数据加载失败，请重试'
    }
  } finally {
    if (currentRequest === planSequence) planLoading.value = false
  }
}

function refresh () {
  if (queryDate.value && route.query.trade_date !== queryDate.value) {
    router.replace({ query: { ...route.query, trade_date: queryDate.value } })
  }
  loadStocks()
  loadPlan()
}

function planStatus (status) {
  return {
    eligible: '模拟买入',
    limit_open: '开盘涨停，跳过',
    no_open: '停牌或无开盘价',
    pending: '等待开盘数据'
  }[status] || '—'
}

function resetFilters () {
  keyword.value = ''
  minBoards.value = 1
  exclusions.value = { st: true, cyb: true, kcb: true, bse: true }
  refresh()
}

function openStock (item) {
  router.push({ name: 'stock-kline', params: { symbol: item.symbol }, query: { name: item.name || '' } })
}

onMounted(async () => {
  try {
    if (!queryDate.value) queryDate.value = await tradeCalendarApi.getLatest() || ''
    if (queryDate.value) refresh()
    else error.value = '暂无可用交易日'
  } catch {
    error.value = '交易日加载失败，请刷新页面重试'
  }
})
</script>

<template>
  <div class="leading-stocks page">
    <PageHero />

    <div class="filters">
      <label class="field">
        <span>交易日</span>
        <input v-model="queryDate" type="date" @change="refresh" />
      </label>
      <label class="field">
        <span>代码 / 名称</span>
        <input v-model="keyword" type="search" placeholder="搜索当前榜单" @input="pageNum = 1" />
      </label>
      <div class="board-filter" role="group" aria-label="板数筛选">
        <span class="filter-label">板数</span>
        <button :class="{ active: minBoards === 1 }" @click="minBoards = 1; pageNum = 1">全部</button>
        <button :class="{ active: minBoards === 2 }" @click="minBoards = 2; pageNum = 1">2 板以上</button>
        <button :class="{ active: minBoards === 3 }" @click="minBoards = 3; pageNum = 1">3 板以上</button>
      </div>
      <div class="filter-actions">
        <button class="reset" @click="resetFilters">重置</button>
        <button class="search" :disabled="loading || planLoading || !queryDate" @click="refresh">检索</button>
      </div>
    </div>

    <div class="exclusions" aria-label="板块过滤">
      <span class="filter-label">板块过滤</span>
      <label><input v-model="exclusions.st" type="checkbox" @change="refresh" />排除 ST</label>
      <label><input v-model="exclusions.cyb" type="checkbox" @change="refresh" />排除创业板</label>
      <label><input v-model="exclusions.kcb" type="checkbox" @change="refresh" />排除科创板</label>
      <label><input v-model="exclusions.bse" type="checkbox" @change="refresh" />排除北交所</label>
    </div>

    <section class="strategy-panel" aria-label="龙头开盘战法">
      <div class="strategy-header">
        <div>
          <span class="strategy-kicker">OPEN / LEADER</span>
          <h2>龙头开盘战法</h2>
          <p>前一交易日从“涨停统计”选出前三名；今日只在非涨停开盘时按开盘价模拟买入。</p>
        </div>
        <div class="strategy-dates" v-if="plan?.signal_date">信号日 {{ plan.signal_date }} <span>→</span> 买入日 {{ plan.trade_date || '待交易日历' }}</div>
      </div>
      <div v-if="planLoading" class="strategy-state">计算开盘计划中…</div>
      <div v-else-if="planError" class="strategy-state" role="alert">{{ planError }}</div>
      <div v-else-if="!plan?.candidates?.length" class="strategy-state">前一交易日暂无符合条件的涨停股</div>
      <div v-else class="strategy-scroll">
        <table class="strategy-table">
          <thead><tr>
            <th>信号排名</th><th>代码 / 名称</th><th>昨日连板</th><th>买入限价</th><th>今日开盘</th><th>结果</th><th>卖出日 / 开盘价</th><th>毛收益</th>
          </tr></thead>
          <tbody>
            <tr v-for="item in plan.candidates" :key="item.symbol">
              <td class="rank">{{ String(item.rank).padStart(2, '0') }}</td>
              <td class="strategy-name"><strong>{{ item.name }}</strong><router-link class="code-link" :to="{ name: 'stock-kline', params: { symbol: item.symbol }, query: { name: item.name || '' } }"><small>{{ item.symbol }}</small></router-link></td>
              <td>{{ boardLabel(item) }}</td>
              <td>{{ formatPrice(item.buy_limit_price) }}</td>
              <td>{{ formatPrice(item.open_price) }}</td>
              <td :class="{ 'status-buy': item.status === 'eligible' }">{{ planStatus(item.status) }}</td>
              <td>{{ item.exit_date ? `${item.exit_date} / ${formatPrice(item.exit_price)}` : (item.status === 'eligible' ? '等待可卖开盘' : '—') }}</td>
              <td :class="item.gross_return_pct > 0 ? 'up' : item.gross_return_pct < 0 ? 'down' : ''">{{ item.gross_return_pct == null ? '—' : formatPctChg(item.gross_return_pct) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="strategy-note">策略固定排除 ST，其余板块按上方过滤。买入限价＝当日涨停价 − 0.01 元，封板开盘不成交。买入后下一交易日开盘卖出；跌停或停牌则顺延到首次可卖开盘。毛收益未扣手续费与滑点，开盘价成交仅为回测假设。</p>
    </section>

    <div v-if="loading" class="state">加载中…</div>
    <div v-else-if="error" class="state error" role="alert">{{ error }}</div>
    <div v-else-if="!ranked.length" class="state">该交易日暂无符合板块条件的涨停股</div>
    <template v-else>
      <div class="summary">
        <span><strong>{{ ranked.length }}</strong> 只涨停</span>
        <span><strong>{{ maxBoards }}</strong> 板最高</span>
        <span><strong>{{ visible.length }}</strong> 只入榜</span>
        <span class="summary-date">{{ data.trade_date }} · 前一交易日 {{ data.prev_trade_date || '—' }}</span>
      </div>

      <div v-if="leaders.length" class="leaders" aria-label="前三名龙头股">
        <button v-for="item in leaders" :key="item.symbol" class="leader-card" @click="openStock(item)">
          <span class="card-rank">NO. {{ String(item.rank).padStart(2, '0') }}</span>
          <span class="card-name">{{ item.name }}</span>
          <span class="card-symbol">{{ item.symbol }}</span>
          <span class="card-bottom"><strong>{{ boardLabel(item) }}</strong><span>成交额 {{ formatAmount(item.amount) }}</span></span>
        </button>
      </div>

      <div class="ranking-heading">
        <span>涨停龙头候选榜</span>
        <small>板数 ↓ · 窗口天数 ↑ · 成交额 ↓ · 换手率 ↓</small>
      </div>
      <div v-if="!visible.length" class="state">当前筛选条件下暂无候选股</div>
      <template v-else>
        <div class="table-scroll">
          <table class="ranking-table">
            <thead><tr>
              <th>排名</th><th>代码</th><th>名称</th><th>涨停窗口</th><th>收盘</th>
              <th>涨跌幅</th><th>成交额</th><th>换手率</th><th>振幅</th>
            </tr></thead>
            <tbody>
              <tr v-for="item in paged" :key="item.symbol" tabindex="0" @dblclick="openStock(item)" @keydown.enter="openStock(item)">
                <td class="rank">{{ String(item.rank).padStart(2, '0') }}</td>
                <td class="code"><router-link class="code-link" :to="{ name: 'stock-kline', params: { symbol: item.symbol }, query: { name: item.name || '' } }" @click.stop>{{ item.symbol }}</router-link></td>
                <td class="name">{{ item.name }}</td>
                <td class="boards">{{ boardLabel(item) }}</td>
                <td class="up">{{ formatPrice(item.close) }}</td>
                <td class="up">{{ formatPctChg(item.pct_chg) }}</td>
                <td>{{ formatAmount(item.amount) }}</td>
                <td>{{ formatTurnover(item.turnover) }}</td>
                <td>{{ item.amplitude == null ? '—' : `${formatPrice(item.amplitude)}%` }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <BasePagination
          :page-num="pageNum" :page-size="pageSize" :total="visible.length"
          @update:page-num="pageNum = $event" @update:page-size="pageSize = $event; pageNum = 1"
        />
      </template>
      <p class="method-note">候选范围为所选交易日的涨停股。板数与窗口天数沿用涨停统计的 N 天 M 板规则；榜单仅用于观察市场情绪。</p>
    </template>
  </div>
</template>

<style scoped lang="scss">
.page { height: 100%; overflow: auto; padding: 4px 28px 18px; box-sizing: border-box; }
.filters { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 16px 24px; padding: 12px 0; border-bottom: 1px dashed var(--rule); }
.field { display: flex; flex-direction: column; gap: 5px; min-width: 155px; }
.field > span, .filter-label { color: var(--text-faint); font: 10px var(--font-mono); letter-spacing: .12em; }
.field input { width: 100%; box-sizing: border-box; padding: 8px 0; border: 0; border-bottom: 1px solid var(--rule); border-radius: 0; background: transparent; color: var(--text-primary); font: 12px var(--font-mono); outline: none; }
.field input:focus { border-bottom-color: var(--accent); }
.board-filter { display: flex; align-items: center; gap: 5px; }
.board-filter .filter-label { margin-right: 4px; }
.board-filter button { padding: 7px 10px; border: 1px solid var(--rule); border-radius: 3px; background: transparent; color: var(--text-muted); font-size: 11px; cursor: pointer; }
.board-filter button.active { border-color: var(--accent); color: var(--accent); background: var(--accent-subtle); }
.filter-actions { display: flex; align-items: center; gap: 10px; margin-left: auto; }
.filter-actions button { padding: 8px 13px; border: 0; cursor: pointer; font: 11px var(--font-mono); }
.filter-actions .reset { background: transparent; color: var(--text-muted); }
.filter-actions .search { background: var(--accent); border-radius: 3px; color: white; }
.filter-actions .search:disabled { opacity: .5; cursor: default; }
.exclusions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 10px 0; }
.exclusions label { display: inline-flex; align-items: center; gap: 5px; padding: 4px 9px; border: 1px solid var(--rule); border-radius: 999px; color: var(--text-muted); font-size: 11px; cursor: pointer; }
.exclusions input { margin: 0; accent-color: var(--accent); }
.summary { display: flex; flex-wrap: wrap; gap: 10px 22px; padding: 12px 0 16px; color: var(--text-muted); font: 11px var(--font-mono); }
.summary strong { color: var(--text-primary); font-size: 16px; }
.summary-date { margin-left: auto; color: var(--text-faint); }
.leaders { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-bottom: 22px; }
.leader-card { display: flex; flex-direction: column; align-items: flex-start; min-height: 132px; padding: 16px 18px; border: 1px solid var(--rule); border-top: 2px solid var(--accent); border-radius: 4px; background: var(--bg-primary); color: var(--text-primary); text-align: left; cursor: pointer; transition: background .15s, transform .15s; }
.leader-card:hover { background: var(--bg-tertiary); transform: translateY(-2px); }
.card-rank { color: var(--accent); font: 600 10px var(--font-mono); letter-spacing: .14em; }
.card-name { margin-top: 8px; font: 600 19px var(--font-display); }
.card-symbol { margin-top: 2px; color: var(--text-faint); font: 11px var(--font-mono); }
.card-bottom { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; width: 100%; margin-top: auto; color: var(--text-muted); font: 11px var(--font-mono); }
.card-bottom strong { color: var(--up); font-size: 14px; }
.ranking-heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px 20px; padding: 0 0 10px; border-bottom: 1px solid var(--rule); color: var(--text-primary); font: 600 15px var(--font-display); }
.ranking-heading small { color: var(--text-faint); font: 10px var(--font-mono); letter-spacing: .05em; }
.table-scroll { overflow-x: auto; }
.ranking-table { width: 100%; min-width: 830px; border-collapse: collapse; font: 13px var(--font-mono); font-variant-numeric: tabular-nums; }
.ranking-table th, .ranking-table td { padding: 12px 10px; border-bottom: 1px solid var(--rule); text-align: right; white-space: nowrap; }
.ranking-table th { color: var(--text-faint); font-size: 11px; font-weight: 600; }
.ranking-table td { color: var(--text-primary); }
.ranking-table th:first-child, .ranking-table td:first-child, .ranking-table th:nth-child(2), .ranking-table td:nth-child(2), .ranking-table th:nth-child(3), .ranking-table td:nth-child(3) { text-align: left; }
.ranking-table tbody tr { cursor: pointer; }
.ranking-table tbody tr:hover, .ranking-table tbody tr:focus { background: var(--bg-tertiary); outline: none; }
.ranking-table .rank { color: var(--accent); font-weight: 700; }
.ranking-table .code { font-weight: 600; }
.ranking-table .name { font-family: var(--font-body); }
.ranking-table .boards, .ranking-table .up { color: var(--up); }
.state { padding: 42px 12px; text-align: center; color: var(--text-muted); font-size: 13px; }
.state.error { color: var(--up); }
.method-note { margin: 6px 0; color: var(--text-faint); font-size: 11px; line-height: 1.6; }
.strategy-panel { margin: 8px 0 24px; border: 1px solid var(--rule); border-top: 2px solid var(--accent); border-radius: 4px; background: var(--bg-primary); }
.strategy-header { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; padding: 16px 18px 14px; }
.strategy-kicker { color: var(--accent); font: 600 10px var(--font-mono); letter-spacing: .16em; }
.strategy-header h2 { margin: 5px 0; color: var(--text-primary); font: 600 19px var(--font-display); }
.strategy-header p { margin: 0; color: var(--text-muted); font-size: 12px; line-height: 1.5; }
.strategy-dates { flex-shrink: 0; color: var(--text-faint); font: 11px var(--font-mono); }
.strategy-dates span { margin: 0 5px; color: var(--accent); }
.strategy-scroll { overflow-x: auto; }
.strategy-table { width: 100%; min-width: 900px; border-collapse: collapse; font: 12px var(--font-mono); font-variant-numeric: tabular-nums; }
.strategy-table th, .strategy-table td { padding: 12px 16px; border-top: 1px solid var(--rule); text-align: right; white-space: nowrap; }
.strategy-table th { color: var(--text-faint); font-size: 10px; font-weight: 600; }
.strategy-table td { color: var(--text-primary); }
.strategy-table th:first-child, .strategy-table td:first-child, .strategy-table th:nth-child(2), .strategy-table td:nth-child(2) { text-align: left; }
.strategy-table .rank { color: var(--accent); font-weight: 700; }
.strategy-name strong, .strategy-name small { display: block; }
.strategy-name small { color: var(--text-faint); }
.strategy-table .status-buy, .strategy-table .up { color: var(--up); }
.strategy-table .down { color: var(--down); }
.strategy-state { padding: 24px 18px; border-top: 1px solid var(--rule); color: var(--text-muted); font-size: 12px; }
.strategy-note { margin: 0; padding: 10px 18px 12px; border-top: 1px solid var(--rule); color: var(--text-faint); font-size: 11px; line-height: 1.6; }
@media (max-width: 768px) {
  .page { padding: 4px 16px 12px; }
  .filters { align-items: stretch; gap: 12px; }
  .field { flex: 1 1 130px; }
  .board-filter { width: 100%; }
  .board-filter button { flex: 1; }
  .filter-actions { width: 100%; }
  .filter-actions button { flex: 1; min-height: 42px; }
  .summary-date { width: 100%; margin-left: 0; }
  .leaders { grid-template-columns: 1fr; }
  .leader-card { min-height: 108px; }
  .strategy-header { flex-direction: column; align-items: flex-start; }
}
.code-link {
  color: inherit;
  text-decoration: none;

  &:hover {
    color: var(--accent);
  }
}
</style>
