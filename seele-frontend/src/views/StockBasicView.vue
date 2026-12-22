<script setup>
import { reactive, ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { stockBasicApi } from '@/api/stock'
import { useTableSort } from '@/composables/useTableSort'
import StockBasicFilter from '@/components/stock/StockBasicFilter.vue'
import StockBasicTable from '@/components/stock/StockBasicTable.vue'
import BasePagination from '@/components/common/BasePagination.vue'
import PageHero from '@/components/common/PageHero.vue'
import { useSyncTask } from '@/composables/useSyncTask'
import { toast } from '@/composables/useToast'

const router = useRouter()

const loading = ref(false)
const stockList = ref([])
const total = ref(0)
const pageNum = ref(1)
const pageSize = ref(10)
const { syncing, progress, startSync, restoreTasks } = useSyncTask()

function syncSectors () {
  startSync('sector_levels', () => stockBasicApi.syncSectorLevels(), {
    existingMatcher: task => task.job_type === 'sector_levels',
    onDone: task => {
      if (task?.status === 'success') {
        toast.success(`板块同步完成：覆盖 ${task.result?.stocks || 0} 只股票`)
        loadData()
      } else {
        toast.error('板块同步失败：' + (task?.error || '未知错误'))
      }
    }
  })
}

function syncSectorHistory () {
  startSync('sector_history', () => stockBasicApi.syncSectorHistory(), {
    existingMatcher: task => task.job_type === 'sector_history',
    onDone: task => {
      if (task?.status === 'success') {
        toast.success(`板块历史同步完成：${task.result?.rows || 0} 条日线`)
      } else {
        toast.error('板块历史同步失败：' + (task?.error || '未知错误'))
      }
    }
  })
}

let filterForm = reactive({
  symbol: '',
  name: '',
  industry: '',
  area: ''
})

const { sortField, sortOrder, handleSort } = useTableSort({
  defaultField: 'symbol',
  defaultOrder: 'asc',
  onChange: () => loadData()
})

async function loadData () {
  loading.value = true
  try {
    const params = {
      page_num: pageNum.value,
      page_size: pageSize.value,
      sort_field: sortField.value,
      sort_order: sortOrder.value
    }
    if (filterForm.symbol?.trim()) {
      params.symbol = filterForm.symbol.trim()
    }
    if (filterForm.name?.trim()) {
      params.name = filterForm.name.trim()
    }
    if (filterForm.industry?.trim()) {
      params.industry = filterForm.industry.trim()
    }
    if (filterForm.area?.trim()) {
      params.area = filterForm.area.trim()
    }

    const res = await stockBasicApi.pageQuery(params)
    const list = (res?.list || []).map(item => ({
      id: item.id,
      symbol: item.symbol,
      name: item.name,
      industry: item.industry,
      area: item.area,
      market: item.market,
      listDate: item.list_date,
      roe: item.roe,
      grossProfitRatio: item.gross_profit_ratio,
      netProfitRatio: item.net_profit_ratio,
      netProfitYoy: item.net_profit_yoy,
      revenueYoy: item.revenue_yoy,
      sectorLevels: item.sector_levels || []
    }))

    stockList.value = list
    total.value = res?.total || 0
  } catch (error) {
    console.error('加载股票基本信息失败:', error)
    stockList.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

async function handleSearch () {
  pageNum.value = 1
  await loadData()
}

async function handleReset () {
  filterForm.symbol = ''
  filterForm.name = ''
  filterForm.industry = ''
  filterForm.area = ''
  sortField.value = 'symbol'
  sortOrder.value = 'asc'
  pageNum.value = 1
  await loadData()
}

async function handlePageChange (newPage) {
  pageNum.value = newPage
  await loadData()
}

async function handlePageSizeChange (newSize) {
  pageSize.value = newSize
  pageNum.value = 1
  await loadData()
}

function handleRowDblClick (item) {
  router.push({
    name: 'stock-financial',
    params: { symbol: item.symbol },
    query: { name: item.name }
  })
}

onMounted(() => {
  loadData()
  restoreTasks([
    task => task.job_type === 'sector_levels' ? 'sector_levels' : null,
    task => task.job_type === 'sector_history' ? 'sector_history' : null
  ], { onDone: loadData })
})
</script>

<template>
  <div class="stock-basic page">
    <PageHero />
    <div class="sector-actions">
      <button :disabled="syncing.sector_levels" @click="syncSectors">{{ syncing.sector_levels ? '板块同步中…' : '同步三级板块' }}</button>
      <span v-if="syncing.sector_levels">{{ progress.sector_levels?.current || 0 }}/{{ progress.sector_levels?.total || 0 }}</span>
      <button :disabled="syncing.sector_history" @click="syncSectorHistory">{{ syncing.sector_history ? '历史补录中…' : '补录板块历史' }}</button>
      <span v-if="syncing.sector_history">{{ progress.sector_history?.current || 0 }}/{{ progress.sector_history?.total || 0 }}</span>
    </div>

    <StockBasicFilter
      v-model="filterForm"
      @search="handleSearch"
      @reset="handleReset"
    />

    <StockBasicTable
      :list="stockList"
      :sort-field="sortField"
      :sort-order="sortOrder"
      :loading="loading"
      @sort="handleSort"
      @row-dblclick="handleRowDblClick"
    />

    <BasePagination
      v-if="total > 0"
      :page-num="pageNum"
      :page-size="pageSize"
      :total="total"
      @update:page-num="handlePageChange"
      @update:page-size="handlePageSizeChange"
    />
  </div>
</template>

<style scoped lang="scss">
.stock-basic {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 4px 28px 18px;
  box-sizing: border-box;
  overflow: hidden;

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
.sector-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 8px 0; font-size: 12px; }
.sector-actions button { padding: 6px 12px; border: 1px solid var(--rule); border-radius: 4px; color: var(--text-primary); background: var(--bg-tertiary); cursor: pointer; }
.sector-actions button:disabled { opacity: .5; cursor: wait; }
</style>
