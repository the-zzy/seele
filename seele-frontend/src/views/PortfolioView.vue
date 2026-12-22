<script setup>
import { ref, reactive, onMounted, computed, nextTick, watch, toRef } from 'vue'
import { useRouter } from 'vue-router'
import { useEChart } from '@/composables/useEChart'
import { useViewport } from '@/composables/useViewport'
import { useFixedRows } from '@/composables/useFixedRows'
import { toast } from '@/composables/useToast'
import { useTableSort } from '@/composables/useTableSort'
import { portfolioApi } from '@/api/portfolio'
import PageHero from '@/components/common/PageHero.vue'
import PortfolioStatsCards from '@/components/portfolio/PortfolioStatsCards.vue'
import PortfolioTradeModal from '@/components/portfolio/PortfolioTradeModal.vue'
import PortfolioDayTradeModal from '@/components/portfolio/PortfolioDayTradeModal.vue'
import PortfolioPositionTable from '@/components/portfolio/PortfolioPositionTable.vue'
import PortfolioTradeTable from '@/components/portfolio/PortfolioTradeTable.vue'
import BasePagination from '@/components/common/BasePagination.vue'
import MobileCardList from '@/components/common/MobileCardList.vue'

// 统计数据
const summary = ref({
  total_invested: 0,
  total_market_value: 0,
  total_pnl: 0,
  total_pnl_pct: 0,
  realized_pnl: 0,
  unrealized_pnl: 0,
  position_count: 0,
  initial_capital: 35000,
  total_return_pct: 0
})

const config = ref({
  initial_capital: 35000,
  commission_rate: 0.000235,
  stamp_tax_rate: 0.0005,
  transfer_rate: 0.00001
})

const router = useRouter()
const { isMobile } = useViewport()

// 列表数据
const positions = ref([])
const trades = ref([])
const closedList = ref([])
const loading = ref(false)

// 交易记录分页
const tradePageNum = ref(1)
const tradePageSize = ref(10)
const tradeTotal = ref(0)

// 已清仓分页
const closedPageNum = ref(1)
const closedPageSize = ref(10)
const closedTotal = ref(0)

// 标签页
const activeTab = ref('positions') // positions | trades | closed

// 排序状态
const positionSort = useTableSort({ defaultField: 'symbol', defaultOrder: 'asc' })
const tradeSort = useTableSort({ defaultField: 'trade_date', defaultOrder: 'desc' })
const closedSort = useTableSort({ defaultField: 'close_date', defaultOrder: 'desc' })

const sortedClosedList = computed(() => {
  const field = closedSort.sortField.value
  const order = closedSort.sortOrder.value
  const multiplier = order === 'desc' ? -1 : 1

  return [...closedList.value].sort((a, b) => {
    const va = a[field]
    const vb = b[field]

    if (va == null && vb == null) return 0
    if (va == null) return 1 * multiplier
    if (vb == null) return -1 * multiplier

    if (typeof va === 'number' && typeof vb === 'number') {
      return (va - vb) * multiplier
    }

    return String(va).localeCompare(String(vb), 'zh-CN') * multiplier
  })
})

const closedPaddedList = useFixedRows(sortedClosedList)

// 弹窗
const modalVisible = ref(false)
const modalType = ref('BUY')
const editingTrade = ref(null)
const dayTradeModalVisible = ref(false)

// 持仓配置编辑
const configModalVisible = ref(false)
const configForm = reactive({
  initial_capital: '',
  commission_rate: '',
  stamp_tax_rate: '',
  transfer_rate: ''
})

// 预警
const alerts = ref([])
const alertsVisible = ref(true)

// 缺失日线提示弹窗
const missingDailyModalVisible = ref(false)
const missingDailyList = ref([])

// 图表
const trendRef = useEChart()
const dailyPnlRef = useEChart()
const pieRef = useEChart()

async function loadSummary () {
  try {
    const res = await portfolioApi.getSummary()
    summary.value = res || {}
    const cfg = await portfolioApi.getConfig()
    if (cfg) {
      config.value = {
        initial_capital: cfg.initial_capital ?? 35000,
        commission_rate: cfg.commission_rate ?? 0.000235,
        stamp_tax_rate: cfg.stamp_tax_rate ?? 0.0005,
        transfer_rate: cfg.transfer_rate ?? 0.00001
      }
    }
  } catch (e) {
    console.error('加载总览失败:', e)
  }
}

async function loadPositions () {
  try {
    const res = await portfolioApi.getPositions()
    positions.value = res || []
  } catch (e) {
    console.error('加载持仓失败:', e)
  }
}

async function loadAlerts () {
  try {
    const res = await portfolioApi.getAlerts()
    alerts.value = res || []
  } catch (e) {
    console.error('加载预警失败:', e)
  }
}

async function onUpdatePosition (symbol, data) {
  try {
    await portfolioApi.updatePosition(symbol, data)
    await loadPositions()
    await loadAlerts()
  } catch (e) {
    toast.error('更新失败: ' + (e.message || '未知错误'))
  }
}

async function loadTrades () {
  try {
    const res = await portfolioApi.getTrades({
      page_num: tradePageNum.value,
      page_size: tradePageSize.value
    })
    trades.value = res?.list || []
    tradeTotal.value = res?.total || 0
  } catch (e) {
    console.error('加载交易记录失败:', e)
  }
}

async function loadClosed () {
  try {
    const res = await portfolioApi.getClosed({
      page_num: closedPageNum.value,
      page_size: closedPageSize.value
    })
    closedList.value = res?.list || []
    closedTotal.value = res?.total || 0
  } catch (e) {
    console.error('加载清仓记录失败:', e)
  }
}

function pnlClass (v) {
  if (v == null) return ''
  const n = Number(v)
  if (n > 0) return 'up'
  if (n < 0) return 'down'
  return ''
}

function getThemeColor (name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#999'
}

async function loadDailyPnl () {
  try {
    const res = await portfolioApi.getDailyPnl()
    const list = res || []
    renderTrendChart(list, summary.value.initial_capital || 0)
    renderDailyPnlChart(list)
  } catch (e) {
    console.error('加载每日盈亏失败:', e)
  }
}

async function loadDistribution () {
  try {
    const res = await portfolioApi.getDistribution()
    renderPieChart(res || [])
  } catch (e) {
    console.error('加载分布失败:', e)
  }
}

function renderTrendChart (list, initialCapital) {
  if (!list.length) return
  const dates = list.map(i => i.date)
  const totalAssets = list.map(i => Number((initialCapital || 0) + i.cumulative_pnl).toFixed(2))

  trendRef.init({
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'cross', label: { backgroundColor: '#6a7985' } },
      formatter: p => {
        const d = p[0]
        return `${d.name}<br/>总资产: ${Number(d.value).toFixed(2)}`
      }
    },
    grid: { left: 50, right: 20, top: 20, bottom: 25 },
    xAxis: {
      type: 'category',
      data: dates,
      axisLine: { lineStyle: { color: 'var(--rule)' } },
      axisLabel: { color: 'var(--text-muted)', fontSize: 10 }
    },
    yAxis: {
      type: 'value',
      axisLine: { show: false },
      splitLine: { show: false },
      axisLabel: { color: 'var(--text-muted)', fontSize: 10 }
    },
    series: [
      {
        type: 'line',
        data: totalAssets,
        smooth: true,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { color: '#3b82f6', width: 2 },
        itemStyle: { color: '#3b82f6', borderWidth: 2, borderColor: '#fff' },
        areaStyle: { color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: 'rgba(59,130,246,0.25)' }, { offset: 1, color: 'rgba(59,130,246,0.02)' }] } }
      }
    ]
  })
}

function renderDailyPnlChart (list) {
  if (!list.length) return
  const dates = list.map(i => i.date)
  const dailyPnls = list.map(i => i.daily_pnl)
  const upColor = getThemeColor('--up')
  const downColor = getThemeColor('--down')

  dailyPnlRef.init({
    tooltip: { trigger: 'axis', formatter: p => `${p[0].name}<br/>当日盈亏: ${Number(p[0].value).toFixed(2)}` },
    grid: { left: 50, right: 20, top: 20, bottom: 25 },
    xAxis: {
      type: 'category',
      data: dates,
      axisLine: { lineStyle: { color: 'var(--rule)' } },
      axisLabel: { color: 'var(--text-muted)', fontSize: 10 }
    },
    yAxis: {
      type: 'value',
      axisLine: { show: false },
      splitLine: { lineStyle: { color: 'var(--rule)' } },
      axisLabel: { color: 'var(--text-muted)', fontSize: 10 }
    },
    series: [{
      type: 'bar',
      data: dailyPnls.map(v => ({
        value: v,
        itemStyle: { color: v >= 0 ? upColor : downColor }
      })),
      barWidth: '60%'
    }]
  })
}

let lastPieList = null

watch(isMobile, () => {
  if (lastPieList) nextTick(() => renderPieChart(lastPieList))
})

function renderPieChart (list) {
  const initialCapital = summary.value.initial_capital || 0
  const totalPnl = summary.value.total_pnl || 0
  const totalMarketValue = summary.value.total_market_value || 0
  const totalAsset = initialCapital + totalPnl
  const cash = totalAsset - totalMarketValue
  const colors = ['#3b82f6', '#10b981', '#f59e0b', '#8b5cf6', '#ec4899', '#06b6d4', '#f97316']
  const cashColor = '#64748b'
  const data = list.map((i, idx) => ({
    name: i.name,
    value: i.ratio,
    itemStyle: {
      color: colors[idx % colors.length],
      borderRadius: 4,
      borderColor: 'var(--bg-secondary)',
      borderWidth: 2
    }
  }))
  if (cash > 0 && totalAsset > 0) {
    data.push({
      name: '空余资金',
      value: Number((cash / totalAsset * 100).toFixed(4)),
      itemStyle: {
        color: cashColor,
        borderRadius: 4,
        borderColor: 'var(--bg-secondary)',
        borderWidth: 2
      }
    })
  }
  lastPieList = list
  if (!data.length) {
    pieRef.init({ series: [{ type: 'pie', data: [] }] })
    return
  }
  pieRef.init({
    tooltip: {
      trigger: 'item',
      confine: true,
      formatter: p => `${p.name}<br/>占总资产: ${p.percent}%`
    },
    legend: isMobile.value
      ? { orient: 'horizontal', bottom: 0, left: 'center', type: 'scroll', textStyle: { color: 'var(--text-secondary)', fontSize: 11 } }
      : { orient: 'vertical', right: 10, top: 'center', textStyle: { color: 'var(--text-secondary)', fontSize: 11 } },
    series: [{
      type: 'pie',
      radius: ['40%', '70%'],
      center: isMobile.value ? ['50%', '42%'] : ['40%', '50%'],
      data,
      label: { show: false }
    }]
  })
}

async function refreshAll () {
  loading.value = true
  await Promise.all([
    loadSummary(),
    loadPositions(),
    loadDailyPnl(),
    loadDistribution(),
    loadAlerts()
  ])
  if (activeTab.value === 'trades') {
    await loadTrades()
  }
  if (activeTab.value === 'closed') {
    await loadClosed()
  }
  loading.value = false
}

async function onSyncPositions () {
  try {
    const result = await portfolioApi.syncPositions()
    await refreshAll()
    if (!showDailyWarning(result)) toast.success('持仓同步成功')
  } catch (e) {
    toast.error('同步失败: ' + (e.message || '未知错误'))
  }
}

async function onRebuildDaily () {
  try {
    await portfolioApi.rebuildDailyData()
    await refreshAll()
    toast.success('资产数据重建成功')
  } catch (e) {
    handlePortfolioError(e, '重建失败: ')
  }
}

function openModal (type) {
  editingTrade.value = null
  modalType.value = type
  modalVisible.value = true
}

function openDayTradeModal () {
  dayTradeModalVisible.value = true
}

function openEditModal (item) {
  editingTrade.value = item
  modalType.value = item.trade_type
  modalVisible.value = true
}

function openConfigModal () {
  configForm.initial_capital = String(config.value.initial_capital ?? 35000)
  configForm.commission_rate = String(config.value.commission_rate ?? 0.000235)
  configForm.stamp_tax_rate = String(config.value.stamp_tax_rate ?? 0.0005)
  configForm.transfer_rate = String(config.value.transfer_rate ?? 0.00001)
  configModalVisible.value = true
}

async function onUpdateConfig () {
  const initialCapital = Number(configForm.initial_capital)
  if (!initialCapital || initialCapital <= 0) {
    toast.warning('请输入有效的初始资金')
    return
  }
  const payload = {
    initial_capital: initialCapital,
    commission_rate: Number(configForm.commission_rate),
    stamp_tax_rate: Number(configForm.stamp_tax_rate),
    transfer_rate: Number(configForm.transfer_rate)
  }
  try {
    await portfolioApi.updateConfig(payload)
    configModalVisible.value = false
    await loadSummary()
  } catch (e) {
    toast.error('设置失败: ' + (e.message || '未知错误'))
  }
}

async function onSubmitTrade (data) {
  try {
    let result
    if (data.id != null) {
      result = await portfolioApi.updateTrade(data.id, data)
    } else {
      result = await portfolioApi.createTrade(data)
    }
    modalVisible.value = false
    editingTrade.value = null
    await refreshAll()
    showDailyWarning(result)
  } catch (e) {
    handlePortfolioError(e, data.id != null ? '更新失败: ' : '录入失败: ')
  }
}

function showDailyWarning (result) {
  if (!result?.daily_data_warning?.length) return false
  missingDailyList.value = result.daily_data_warning
  missingDailyModalVisible.value = true
  return true
}

function handlePortfolioError (e, defaultMsg) {
  const msg = e.message || ''
  if (msg.includes('缺失日线收盘价') && e.payload?.data) {
    missingDailyList.value = e.payload.data
    missingDailyModalVisible.value = true
  } else {
    toast.error(defaultMsg + msg)
  }
}

async function onSubmitDayTrade (data) {
  try {
    const result = await portfolioApi.createDayTrade(data)
    dayTradeModalVisible.value = false
    await refreshAll()
    showDailyWarning(result)
  } catch (e) {
    handlePortfolioError(e, '做T录入失败: ')
  }
}

async function onDeleteTrade (id) {
  try {
    const result = await portfolioApi.deleteTrade(id)
    await refreshAll()
    showDailyWarning(result)
  } catch (e) {
    handlePortfolioError(e, '删除失败: ')
  }
}

function onTradePageChange (page) {
  tradePageNum.value = page
  loadTrades()
}

function onTradePageSizeChange (size) {
  tradePageSize.value = size
  tradePageNum.value = 1
  loadTrades()
}

function onClosedPageChange (page) {
  closedPageNum.value = page
  loadClosed()
}

function onClosedPageSizeChange (size) {
  closedPageSize.value = size
  closedPageNum.value = 1
  loadClosed()
}

watch(activeTab, (tab) => {
  if (tab === 'trades') loadTrades()
  if (tab === 'closed') loadClosed()
})

onMounted(() => {
  refreshAll()
})
</script>

<template>
  <div class="portfolio page">
    <PageHero>
      <template #actions>
        <span class="capital-hint">初始资金 {{ (summary.initial_capital || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}</span>
        <button class="btn-config" @click="onSyncPositions">同步持仓</button>
        <button class="btn-config" @click="onRebuildDaily">重建资产</button>
        <button class="btn-config" @click="openConfigModal">配置</button>
        <button class="btn-buy" @click="openModal('BUY')">+ 买入</button>
        <button class="btn-sell" @click="openModal('SELL')">- 卖出</button>
        <button class="btn-daytrade" @click="openDayTradeModal">做T</button>
      </template>
    </PageHero>

    <PortfolioStatsCards :summary="summary" />

    <!-- 预警提示 -->
    <div v-if="alerts.length && alertsVisible" class="alert-banner">
      <div class="alert-header">
        <span class="alert-icon">⚠️</span>
        <span class="alert-title">持仓预警 {{ alerts.length }} 条</span>
        <button class="alert-close" @click="alertsVisible = false">&times;</button>
      </div>
      <div class="alert-list">
        <div
          v-for="alert in alerts"
          :key="alert.symbol + alert.alert_type"
          class="alert-item"
          :class="alert.alert_type"
        >
          <span class="alert-symbol">{{ alert.name }} ({{ alert.symbol }})</span>
          <span class="alert-type">{{ alert.alert_type === 'stop_loss' ? '止损' : '止盈' }}</span>
          <span class="alert-price">现价 {{ Number(alert.current_price).toFixed(2) }}</span>
          <span class="alert-target">目标 {{ Number(alert.target_price).toFixed(2) }}</span>
          <span class="alert-pnl" :class="pnlClass(alert.pnl_pct)">{{ alert.pnl_pct > 0 ? '+' : '' }}{{ alert.pnl_pct }}%</span>
        </div>
      </div>
    </div>

    <div class="charts-grid">
      <div class="chart-card">
        <div class="chart-title">资产趋势</div>
        <div :ref="trendRef.chartRef" class="chart-body" />
      </div>
      <div class="chart-card">
        <div class="chart-title">每日盈亏</div>
        <div :ref="dailyPnlRef.chartRef" class="chart-body" />
      </div>
      <div class="chart-card">
        <div class="chart-title">持仓占比</div>
        <div :ref="pieRef.chartRef" class="chart-body" />
      </div>
    </div>

    <div class="tabs">
      <button
        class="tab"
        :class="{ active: activeTab === 'positions' }"
        @click="activeTab = 'positions'"
      >
        当前持仓
      </button>
      <button
        class="tab"
        :class="{ active: activeTab === 'trades' }"
        @click="activeTab = 'trades'"
      >
        交易记录
      </button>
      <button
        class="tab"
        :class="{ active: activeTab === 'closed' }"
        @click="activeTab = 'closed'"
      >
        已清仓
      </button>
    </div>

    <PortfolioPositionTable
      v-if="activeTab === 'positions'"
      :list="positions"
      :loading="loading"
      :sort-field="positionSort.sortField"
      :sort-order="positionSort.sortOrder"
      @sort="positionSort.handleSort"
      @update-position="onUpdatePosition"
    />

    <template v-if="activeTab === 'trades'">
      <PortfolioTradeTable
        :list="trades"
        :loading="loading"
        :sort-field="tradeSort.sortField"
        :sort-order="tradeSort.sortOrder"
        @sort="tradeSort.handleSort"
        @edit="openEditModal"
        @delete="onDeleteTrade"
      />
      <BasePagination
        v-if="tradeTotal > 0"
        :page-num="tradePageNum"
        :page-size="tradePageSize"
        :total="tradeTotal"
        @update:page-num="onTradePageChange"
        @update:page-size="onTradePageSizeChange"
      />
    </template>

    <template v-if="activeTab === 'closed'">
      <div class="table-section">
        <div class="section-title">
          已清仓记录
          <span v-if="closedTotal" class="section-count">{{ closedTotal }} 笔</span>
        </div>
        <div v-if="loading" class="state loading">加载中…</div>
        <div v-else-if="!closedList.length" class="state empty">暂无记录</div>
        <MobileCardList
          v-else-if="isMobile"
          :list="closedList"
          key-field="id"
        >
          <template #default="{ item }">
            <div class="closed-card">
              <div class="card-header">
                <span class="card-symbol">{{ item.symbol }}</span>
                <span class="card-name">{{ item.name }}</span>
              </div>
              <div class="card-fields">
                <div class="card-field">
                  <span class="field-label">总买入</span>
                  <span class="field-value">{{ Number(item.total_buy_amount).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}</span>
                </div>
                <div class="card-field">
                  <span class="field-label">总卖出</span>
                  <span class="field-value">{{ Number(item.total_sell_amount).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}</span>
                </div>
                <div class="card-field">
                  <span class="field-label">实现盈亏</span>
                  <span
                    class="field-value"
                    :class="Number(item.realized_pnl) > 0 ? 'up' : Number(item.realized_pnl) < 0 ? 'down' : ''"
                  >{{ Number(item.realized_pnl).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }}</span>
                </div>
              </div>
            </div>
          </template>
        </MobileCardList>
        <div v-else class="table-wrap">
          <table class="stock-table">
            <thead>
              <tr>
                <th class="sortable" @click="closedSort.handleSort('symbol')"><span class="th-label">股票代码</span><span class="sort-icon">{{ closedSort.getSortIcon('symbol') }}</span></th>
                <th class="sortable" @click="closedSort.handleSort('name')"><span class="th-label">股票名称</span><span class="sort-icon">{{ closedSort.getSortIcon('name') }}</span></th>
                <th class="sortable num" @click="closedSort.handleSort('total_buy_amount')"><span class="th-label">总买入</span><span class="sort-icon">{{ closedSort.getSortIcon('total_buy_amount') }}</span></th>
                <th class="sortable num" @click="closedSort.handleSort('total_sell_amount')"><span class="th-label">总卖出</span><span class="sort-icon">{{ closedSort.getSortIcon('total_sell_amount') }}</span></th>
                <th class="sortable num" @click="closedSort.handleSort('realized_pnl')"><span class="th-label">实现盈亏</span><span class="sort-icon">{{ closedSort.getSortIcon('realized_pnl') }}</span></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(item, index) in closedPaddedList"
                :key="item === null ? `empty-${index}` : (item.id || item.symbol || index)"
                class="data-row"
                :class="{ 'empty-row': item === null }"
              >
                <template v-if="item">
                  <td class="mono">{{ item.symbol }}</td>
                  <td>{{ item.name }}</td>
                  <td class="num">{{ Number(item.total_buy_amount).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2}) }}</td>
                  <td class="num">{{ Number(item.total_sell_amount).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2}) }}</td>
                  <td class="num" :class="Number(item.realized_pnl) > 0 ? 'up' : Number(item.realized_pnl) < 0 ? 'down' : ''">
                    {{ Number(item.realized_pnl).toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2}) }}
                  </td>
                </template>
                <template v-else>
                  <td v-for="col in ['symbol','name','total_buy','total_sell','realized_pnl']" :key="col">&nbsp;</td>
                </template>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <BasePagination
        v-if="closedTotal > 0"
        :page-num="closedPageNum"
        :page-size="closedPageSize"
        :total="closedTotal"
        @update:page-num="onClosedPageChange"
        @update:page-size="onClosedPageSizeChange"
      />
    </template>

    <PortfolioTradeModal
      v-model:visible="modalVisible"
      :type="modalType"
      :positions="positions"
      :edit-data="editingTrade"
      :config="config"
      @submit="onSubmitTrade"
    />

    <PortfolioDayTradeModal
      v-model:visible="dayTradeModalVisible"
      :positions="positions"
      @submit="onSubmitDayTrade"
    />

    <!-- 缺失日线提示弹窗 -->
    <div v-if="missingDailyModalVisible" class="modal-overlay" @click.self="missingDailyModalVisible = false">
      <div class="modal-panel missing-daily-panel">
        <div class="modal-header">
          <h3 class="modal-title">每日资产数据待补齐</h3>
          <button class="modal-close" @click="missingDailyModalVisible = false">&times;</button>
        </div>
        <div class="modal-body">
          <p class="modal-desc">交易和当前持仓已保存。以下日期缺少收盘价，每日资产曲线暂未更新。同步日线数据后点击“重建每日资产”。</p>
          <div class="missing-daily-list">
            <div v-for="item in missingDailyList" :key="item" class="missing-daily-item">{{ item }}</div>
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn-link" @click="missingDailyModalVisible = false">关闭</button>
          <button class="btn-primary" @click="router.push('/sync-jobs'); missingDailyModalVisible = false">去同步任务</button>
        </div>
      </div>
    </div>

    <!-- 持仓配置设置弹窗 -->
    <div v-if="configModalVisible" class="modal-overlay" @click.self="configModalVisible = false">
      <div class="modal-panel capital-panel">
        <div class="modal-header">
          <h3 class="modal-title">持仓配置</h3>
          <button class="modal-close" @click="configModalVisible = false">&times;</button>
        </div>
        <div class="modal-body">
          <div class="form-row">
            <label>初始资金（元）</label>
            <input v-model="configForm.initial_capital" placeholder="如 35000" type="number" step="1">
          </div>
          <div class="form-row">
            <label>佣金费率</label>
            <input v-model="configForm.commission_rate" placeholder="如 0.000235" type="number" step="0.000001">
          </div>
          <div class="form-row">
            <label>印花税税率</label>
            <input v-model="configForm.stamp_tax_rate" placeholder="如 0.0005" type="number" step="0.000001">
          </div>
          <div class="form-row">
            <label>过户费费率</label>
            <input v-model="configForm.transfer_rate" placeholder="如 0.00001" type="number" step="0.000001">
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn-link" @click="configModalVisible = false">取消</button>
          <button class="btn-primary" @click="onUpdateConfig">确认</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
.portfolio {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 4px 28px 18px;
  box-sizing: border-box;
  overflow: auto;

  @media (max-width: 768px) {
    height: auto;
    min-height: 100%;
    padding: 4px 16px 12px;
    overflow: visible;

    :deep(.table-section) {
      flex: none;
      overflow: visible;
    }
  }
}

.alert-banner {
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 8px;
  margin-bottom: 12px;
  overflow: hidden;
}

.alert-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--rule);
}

.alert-icon {
  font-size: 14px;
}

.alert-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-primary);
  flex: 1;
}

.alert-close {
  background: transparent;
  border: none;
  color: var(--text-muted);
  font-size: 18px;
  cursor: pointer;
  padding: 0;
  width: 24px;
  height: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;

  &:hover {
    background: var(--bg-tertiary);
    color: var(--text-primary);
  }
}

.alert-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
  background: var(--rule);
}

.alert-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 12px;
  background: var(--bg-secondary);
  font-size: 12px;

  &.stop_loss {
    background: rgba(239, 68, 68, 0.04);
  }

  &.take_profit {
    background: rgba(16, 185, 129, 0.04);
  }

  @media (max-width: 768px) {
    flex-wrap: wrap;
    gap: 6px 12px;

    .alert-pnl {
      margin-left: 0;
      width: 100%;
      text-align: right;
    }
  }
}

.alert-symbol {
  font-family: var(--font-mono);
  color: var(--text-primary);
  min-width: 120px;
}

.alert-type {
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 10px;
  font-weight: 600;
  color: #fff;
  background: var(--text-muted);

  .stop_loss & {
    background: var(--up);
  }

  .take_profit & {
    background: var(--down);
  }
}

.alert-price, .alert-target {
  color: var(--text-secondary);
  font-family: var(--font-mono);
}

.alert-pnl {
  margin-left: auto;
  font-family: var(--font-mono);
  font-weight: 600;

  &.up {
    color: var(--up);
  }

  &.down {
    color: var(--down);
  }
}

.capital-hint {
  font-size: 13px;
  color: var(--text-faint);
  margin-right: 8px;
  font-family: var(--font-mono);
}

.btn-config {
  padding: 7px 14px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  color: var(--text-secondary);
  background: transparent;

  &:hover {
    border-color: var(--accent);
    color: var(--accent);
  }
}

.btn-primary {
  padding: 7px 16px;
  border: none;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  color: #fff;
  background: var(--accent);

  &:hover {
    background: var(--accent-hover);
  }
}

.btn-buy {
  padding: 7px 16px;
  border: none;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  color: #fff;
  background: var(--up);

  &:hover {
    background: #e04345;
  }
}

.btn-sell {
  padding: 7px 16px;
  border: none;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  color: #fff;
  background: var(--accent);

  &:hover {
    background: var(--accent-hover);
  }
}

.btn-daytrade {
  padding: 7px 16px;
  border: none;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  color: #fff;
  background: #8b5cf6;

  &:hover {
    background: #7c3aed;
  }
}

.charts-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 12px;

  @media (max-width: 1200px) {
    grid-template-columns: 1fr;
    gap: 10px;
  }
}

.chart-card {
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-height: 200px;
}

.chart-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-primary);
  font-family: var(--font-mono);
  letter-spacing: 0.06em;
}

.chart-body {
  flex: 1;
  min-height: 160px;

  @media (max-width: 768px) {
    min-height: 200px;
  }
}

.tabs {
  display: flex;
  gap: 2px;
  border-bottom: 1px solid var(--rule);
  margin-top: 4px;
}

.tab {
  padding: 8px 16px;
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  color: var(--text-muted);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.2s;
  margin-bottom: -1px;

  &:hover {
    color: var(--text-secondary);
  }

  &.active {
    color: var(--accent);
    border-bottom-color: var(--accent);
    font-weight: 500;
  }
}

.closed-card {
  .card-header {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 12px;
    padding-bottom: 10px;
    border-bottom: 1px solid var(--rule);
  }

  .card-symbol {
    font-family: var(--font-mono);
    font-size: 15px;
    font-weight: 600;
    color: var(--text-primary);
  }

  .card-name {
    flex: 1;
    font-family: var(--font-body);
    font-size: 15px;
    font-weight: 500;
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .card-fields {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 10px 16px;
  }

  .card-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  .field-label {
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--font-mono);
  }

  .field-value {
    font-size: 13px;
    color: var(--text-primary);
  }
}

.table-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 16px;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-count {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-muted);
  font-family: var(--font-mono);
}

.table-wrap {
  overflow: auto;
  border: 1px solid var(--rule);
  border-radius: 8px;

  .stock-table {
    min-width: 720px;

    th.sortable {
      cursor: pointer;
      user-select: none;

      &:hover {
        color: var(--text-primary);
      }
    }

    .th-label {
      margin-right: 4px;
    }

    .sort-icon {
      font-size: 10px;
      color: var(--text-muted);
    }
  }
}

.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.modal-panel {
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 10px;
  width: 420px;
  max-width: 90vw;
  max-height: calc(100dvh - 32px);
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-soft);
}

.capital-panel {
  width: 360px;
}

@media (max-width: 768px) {
  .modal-panel {
    width: calc(100% - 32px);
    max-width: none;
  }

  .capital-panel {
    width: calc(100% - 32px);
  }
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--rule);
}

.modal-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.modal-close {
  background: transparent;
  border: none;
  color: var(--text-muted);
  font-size: 22px;
  line-height: 1;
  cursor: pointer;
  padding: 0;
  width: 28px;
  height: 28px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;

  &:hover {
    background: var(--bg-tertiary);
    color: var(--text-primary);
  }
}

.modal-body {
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow-y: auto;
}

.form-row {
  display: flex;
  flex-direction: column;
  gap: 6px;

  label {
    font-family: var(--font-mono);
    font-size: 9px;
    letter-spacing: 0.18em;
    text-transform: uppercase;
    color: var(--text-faint);
  }

  input {
    padding: 8px 10px;
    background: var(--bg-input);
    color: var(--text-primary);
    border: 1px solid var(--rule);
    border-radius: 6px;
    font-size: 13px;
    outline: none;
    transition: border-color 0.2s;

    &:focus {
      border-color: var(--border-focus);
    }
  }
}

.modal-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 20px 16px;
  border-top: 1px solid var(--rule);
}

.btn-link {
  padding: 7px 14px;
  background: transparent;
  color: var(--text-muted);
  border: none;
  font-size: 13px;
  cursor: pointer;
  border-radius: 6px;

  &:hover {
    color: var(--text-primary);
    background: var(--bg-tertiary);
  }
}

.missing-daily-panel {
  width: 460px;
  max-width: calc(100vw - 32px);
}

.modal-desc {
  margin: 0;
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.6;
}

.missing-daily-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 240px;
  overflow: auto;
  padding: 10px 12px;
  background: var(--bg-primary);
  border: 1px solid var(--rule);
  border-radius: 6px;
}

.missing-daily-item {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-secondary);
  padding: 4px 0;
  border-bottom: 1px solid var(--rule);

  &:last-child {
    border-bottom: none;
  }
}

</style>
