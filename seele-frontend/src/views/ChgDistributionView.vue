<script setup>
import { ref, onMounted } from 'vue'
import { useEChart } from '@/composables/useEChart'
import { toast } from '@/composables/useToast'
import { stockDailyApi } from '@/api/stock'
import PageHero from '@/components/common/PageHero.vue'

const { chartRef, init, dispose } = useEChart()
const chartStartDate = ref('')
const chartEndDate = ref('')
const chartThreshold = ref(2.0)
// 与「基本数据」默认筛选保持一致：换手率≥2%、成交额≥10亿、排除创业板/科创板/北交所（ST 恒被排除）
const chartMinTurnover = ref(2)
const chartMinAmount = ref(10)
const chartExcludeCyb = ref(true)
const chartExcludeKcb = ref(true)
const chartExcludeBse = ref(true)
const chartLoading = ref(false)
const hasData = ref(false)

function getDefaultChartDates () {
  const today = new Date()
  const end = today.toISOString().split('T')[0]
  const start = new Date(today.getTime() - 30 * 24 * 60 * 60 * 1000).toISOString().split('T')[0]
  return { start, end }
}

function buildOption (data) {
  const dates = data.map(item => item.trade_date)
  const percents = data.map(item => item.strong_percent)

  const isDark = document.documentElement.dataset.theme !== 'light'
  const axisColor = isDark ? '#52525b' : '#adb5bd'
  const textColor = isDark ? '#a1a1aa' : '#495057'
  const splitColor = isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.06)'

  return {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      confine: true,
      backgroundColor: isDark ? 'rgba(17, 17, 17, 0.95)' : 'rgba(255,255,255,0.98)',
      borderColor: isDark ? '#2a2a2a' : '#dee2e6',
      textStyle: {
        color: isDark ? '#f5f5f5' : '#212529',
        fontSize: 13
      },
      formatter: (params) => {
        const p = params[0]
        const item = data[p.dataIndex]
        return `${p.name}<br/>总股票数: ${item.total_stocks} 只<br/>上涨: ${item.up_count} / 下跌: ${item.down_count}<br/>强势家数: ${item.strong_count}<br/>占比: ${item.strong_percent}%`
      }
    },
    grid: {
      left: '3%',
      right: '4%',
      bottom: '3%',
      top: '14%',
      containLabel: true
    },
    xAxis: {
      type: 'category',
      data: dates,
      axisLabel: {
        rotate: 45,
        color: textColor,
        fontSize: 12
      },
      axisLine: { lineStyle: { color: axisColor } },
      axisTick: { lineStyle: { color: axisColor } }
    },
    yAxis: {
      type: 'value',
      name: '强势占比',
      nameTextStyle: {
        color: textColor,
        fontSize: 12
      },
      axisLabel: {
        formatter: '{value}%',
        color: textColor,
        fontSize: 12
      },
      axisLine: { lineStyle: { color: axisColor } },
      splitLine: { lineStyle: { color: splitColor } }
    },
    series: [
      {
        name: '涨幅占比',
        type: 'bar',
        data: percents,
        itemStyle: {
          color: '#3b82f6',
          borderRadius: [4, 4, 0, 0]
        },
        barWidth: '58%',
        label: {
          show: true,
          position: 'top',
          formatter: '{c}%',
          fontSize: window.innerWidth < 768 ? 9 : 12,
          color: textColor
        }
      }
    ]
  }
}

function initChart (data) {
  init(buildOption(data))
}

async function handleChartQuery () {
  if (!chartStartDate.value || !chartEndDate.value) {
    toast.warning('请选择日期范围')
    return
  }
  if (chartStartDate.value > chartEndDate.value) {
    toast.warning('开始日期不能晚于结束日期')
    return
  }

  chartLoading.value = true
  try {
    const extra = {}
    if (chartMinTurnover.value !== '' && chartMinTurnover.value != null) {
      extra.min_turnover = Number(chartMinTurnover.value)
    }
    if (chartMinAmount.value !== '' && chartMinAmount.value != null) {
      extra.min_amount = Number(chartMinAmount.value) * 1e8
    }
    extra.exclude_cyb = chartExcludeCyb.value
    extra.exclude_kcb = chartExcludeKcb.value
    extra.exclude_bse = chartExcludeBse.value
    const data = await stockDailyApi.getPctChgDistribution(
      chartStartDate.value,
      chartEndDate.value,
      chartThreshold.value,
      extra
    )
    const dataList = data?.list || []
    hasData.value = dataList.length > 0
    if (dataList.length > 0) {
      initChart(dataList)
    } else {
      dispose()
    }
  } catch (error) {
    console.error('加载涨幅分布数据失败:', error)
    hasData.value = false
    dispose()
  } finally {
    chartLoading.value = false
  }
}

onMounted(() => {
  const { start, end } = getDefaultChartDates()
  chartStartDate.value = start
  chartEndDate.value = end
  handleChartQuery()
})
</script>

<template>
  <div class="chg-distribution picker-page">
    <PageHero />

    <div class="filter-section chart-filters">
      <div class="filter-item">
        <label>开始日期</label>
        <input v-model="chartStartDate" type="date" />
      </div>
      <div class="filter-item">
        <label>结束日期</label>
        <input v-model="chartEndDate" type="date" />
      </div>
      <div class="filter-item">
        <label>强势阈值 (%)</label>
        <input v-model.number="chartThreshold" type="number" step="0.1" min="0" />
      </div>
      <div class="filter-item">
        <label>换手率 ≥ (%)</label>
        <input v-model.number="chartMinTurnover" type="number" step="0.5" min="0" />
      </div>
      <div class="filter-item">
        <label>成交额 ≥ (亿)</label>
        <input v-model.number="chartMinAmount" type="number" step="1" min="0" />
      </div>
      <div class="filter-item filter-checks">
        <label>板块过滤</label>
        <div class="filter-row">
          <label class="checkbox-label"><input v-model="chartExcludeCyb" type="checkbox" />排除创业板</label>
          <label class="checkbox-label"><input v-model="chartExcludeKcb" type="checkbox" />排除科创板</label>
          <label class="checkbox-label"><input v-model="chartExcludeBse" type="checkbox" />排除北交所</label>
        </div>
      </div>
      <div class="filter-item filter-actions">
        <button class="btn-primary" @click="handleChartQuery">查询分布</button>
      </div>
    </div>

    <div ref="chartRef" class="chart-container"></div>
    <div v-if="chartLoading" class="chart-loading">加载图表中…</div>
    <div v-else-if="!hasData" class="chart-loading">暂无符合筛选条件的分布数据</div>

  </div>
</template>

<style scoped lang="scss">
@import '~@/styles/picker';

.chart-filters {
  flex-shrink: 0;

  .filter-actions {
    margin-left: auto;
  }
}

.chart-container {
  flex: 1;
  min-height: 0;
  margin-top: 12px;
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 4px;
  position: relative;
  height: 360px;

  &::before {
    content: '';
    position: absolute;
    inset: 0;
    pointer-events: none;
    border-radius: 4px;
    box-shadow: var(--shadow-soft);
  }

  @media (max-width: 768px) {
    flex: 0 0 auto;
    height: 320px;
    min-height: 320px;
  }
}

.chart-loading {
  text-align: center;
  padding: 12px;
  font-family: var(--font-body);
  color: var(--text-faint);
  font-size: 13px;
}

@media (max-width: 768px) {
  .chart-filters {
    flex-wrap: wrap;

    .filter-item {
      flex: 1 1 45%;
      min-width: 140px;

      &.filter-checks {
        flex: 1 1 100%;
      }

      input {
        width: 100%;
        box-sizing: border-box;
        min-height: var(--touch-target);
      }
    }

    .filter-actions {
      margin-left: 0;
      width: 100%;

      button {
        width: 100%;
        min-height: var(--touch-target);
      }
    }
  }
}

</style>
