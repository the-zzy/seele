<script setup>
import { reactive, watch, ref, onMounted, onUnmounted } from 'vue'
import { portfolioApi } from '@/api/portfolio'
import { toast } from '@/composables/useToast'

const props = defineProps({
  visible: { type: Boolean, default: false },
  type: { type: String, default: 'BUY' }, // BUY / SELL
  positions: { type: Array, default: () => [] },
  editData: { type: Object, default: null },
  config: {
    type: Object,
    default: () => ({
      commission_rate: 0.000235,
      stamp_tax_rate: 0.0005,
      transfer_rate: 0.00001
    })
  }
})

const emit = defineEmits(['update:visible', 'submit'])

const form = reactive({
  symbol: '',
  name: '',
  trade_date: '',
  price: '',
  quantity: '',
  stampTax: '',
  transferFee: '',
  commission: '',
  totalFee: '',
  dividend: '',
  remark: ''
})

const showDropdown = ref(false)
const searchKeyword = ref('')
const searchResults = ref([])
const searchLoading = ref(false)
let searchTimer = null
let searchRequestId = 0

watch(() => props.visible, (val) => {
  if (val) {
    if (props.editData) {
      // 编辑模式：预填充数据
      form.symbol = props.editData.symbol || ''
      form.name = props.editData.name || ''
      form.trade_date = props.editData.trade_date || ''
      form.price = props.editData.price != null ? String(props.editData.price) : ''
      form.quantity = props.editData.quantity != null ? String(props.editData.quantity) : ''
      form.stampTax = props.editData.stamp_tax != null ? String(props.editData.stamp_tax) : ''
      form.transferFee = props.editData.transfer_fee != null ? String(props.editData.transfer_fee) : ''
      form.commission = props.editData.commission != null ? String(props.editData.commission) : ''
      const commission = Number(form.commission || 0)
      const stampTax = Number(form.stampTax || 0)
      const transferFee = Number(form.transferFee || 0)
      form.totalFee = roundMoney(commission + stampTax + transferFee)
      form.dividend = props.editData.dividend != null ? String(props.editData.dividend) : ''
      form.remark = props.editData.remark || ''
    } else {
      // 新增模式：清空表单
      form.symbol = ''
      form.name = ''
      const today = new Date()
      form.trade_date = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
      form.price = ''
      form.quantity = ''
      form.stampTax = ''
      form.transferFee = ''
      form.commission = ''
      form.totalFee = ''
      form.dividend = ''
      form.remark = ''
    }
    closeDropdown()
  }
})

const stockSelectRef = ref(null)

function toggleDropdown () {
  if (showDropdown.value) closeDropdown()
  else openDropdown()
}

function onDocumentClick (event) {
  if (showDropdown.value && stockSelectRef.value && !stockSelectRef.value.contains(event.target)) {
    closeDropdown()
  }
}

onMounted(() => document.addEventListener('click', onDocumentClick))
onUnmounted(() => document.removeEventListener('click', onDocumentClick))

function openDropdown () {
  showDropdown.value = true
  searchKeyword.value = ''
  if (props.type === 'SELL') {
    searchResults.value = props.positions
  } else {
    loadDefaultList()
  }
}

function closeDropdown () {
  showDropdown.value = false
  searchKeyword.value = ''
  searchResults.value = []
  if (searchTimer) clearTimeout(searchTimer)
  searchRequestId++
  searchLoading.value = false
}

async function loadDefaultList () {
  await doSearch('')
}

function onSearchInput () {
  const kw = searchKeyword.value.trim()
  if (props.type === 'SELL') {
    // 本地过滤持仓
    if (!kw) {
      searchResults.value = props.positions
    } else {
      const lower = kw.toLowerCase()
      searchResults.value = props.positions.filter(p =>
        p.symbol.toLowerCase().includes(lower) ||
        p.name.toLowerCase().includes(lower)
      )
    }
    return
  }
  if (searchTimer) clearTimeout(searchTimer)
  searchRequestId++
  searchTimer = setTimeout(() => doSearch(kw), 300)
}

async function doSearch (kw) {
  const requestId = ++searchRequestId
  searchLoading.value = true
  try {
    const res = await portfolioApi.searchStocks(kw)
    if (requestId === searchRequestId) searchResults.value = res || []
  } catch (e) {
    if (requestId === searchRequestId) searchResults.value = []
  } finally {
    if (requestId === searchRequestId) searchLoading.value = false
  }
}

function onSelectStock (item) {
  form.symbol = item.symbol
  form.name = item.name
  if (props.type === 'SELL' && item.quantity != null) {
    form.quantity = String(item.quantity)
  }
  closeDropdown()
}

function calcFees () {
  const price = Number(form.price)
  const qty = Number(form.quantity)
  if (!price || !qty || qty <= 0) {
    return
  }
  const amount = price * qty
  const commission = Math.max(amount * props.config.commission_rate, 5)
  const stampTax = props.type === 'SELL' ? amount * props.config.stamp_tax_rate : 0
  const transferFee = amount * props.config.transfer_rate
  form.stampTax = roundMoney(stampTax)
  form.transferFee = roundMoney(transferFee)
  form.commission = roundMoney(commission)
  form.totalFee = roundMoney(commission + stampTax + transferFee)
}

function roundMoney (v) {
  return String(Math.round(v * 100) / 100)
}

function syncTotalFee () {
  const commission = Number(form.commission || 0)
  const stampTax = Number(form.stampTax || 0)
  const transferFee = Number(form.transferFee || 0)
  form.totalFee = roundMoney(commission + stampTax + transferFee)
}

watch(() => [form.price, form.quantity, props.type, props.config], calcFees, { deep: true })
watch(() => [form.commission, form.stampTax, form.transferFee], syncTotalFee, { deep: true })

function onClose () {
  emit('update:visible', false)
}

function onSubmit () {
  if (!form.symbol.trim()) {
    toast.warning('请选择股票')
    return
  }
  if (!form.trade_date) {
    toast.warning('请选择交易日期')
    return
  }
  const price = Number(form.price)
  if (!price || price <= 0) {
    toast.warning('请输入有效的成交价格')
    return
  }
  const qty = Number(form.quantity)
  if (!qty || qty <= 0 || !Number.isInteger(qty) || qty % 100 !== 0) {
    toast.warning('请输入有效的成交股数（100股的整数倍）')
    return
  }
  const data = {
    symbol: form.symbol.trim(),
    name: form.name.trim(),
    trade_type: props.type,
    trade_date: form.trade_date,
    price: price,
    quantity: qty
  }
  if (form.stampTax !== '' && form.stampTax != null) {
    data.stamp_tax = Number(form.stampTax)
  }
  if (form.transferFee !== '' && form.transferFee != null) {
    data.transfer_fee = Number(form.transferFee)
  }
  if (form.commission !== '' && form.commission != null) {
    data.commission = Number(form.commission)
  }
  if (form.dividend !== '' && form.dividend != null) {
    data.dividend = Number(form.dividend)
  }
  if (form.remark) data.remark = form.remark.trim()
  if (props.editData) {
    data.id = props.editData.id
  }
  emit('submit', data)
}
</script>

<template>
  <div v-if="visible" class="modal-overlay" @click.self="onClose">
    <div class="modal-panel">
      <div class="modal-header">
        <h3 class="modal-title">{{ props.editData ? '编辑交易' : (type === 'BUY' ? '录入买入' : '录入卖出') }}</h3>
        <button class="modal-close" @click="onClose">&times;</button>
      </div>
      <div class="modal-body">
        <div class="form-row">
          <label>股票</label>
          <div v-if="props.editData" class="stock-display">
            {{ form.symbol }} {{ form.name }}
          </div>
          <div v-else ref="stockSelectRef" class="stock-select">
            <div
              class="select-trigger"
              :class="{ active: showDropdown }"
              @click="toggleDropdown"
            >
              <span v-if="form.symbol" class="trigger-value">
                {{ form.symbol }} {{ form.name }}
              </span>
              <span v-else class="trigger-placeholder">请选择股票</span>
              <span class="trigger-arrow">&#9662;</span>
            </div>
            <div v-if="showDropdown" class="select-dropdown">
              <div class="dropdown-search">
                <input
                  v-model="searchKeyword"
                  placeholder="输入代码或名称搜索"
                  type="text"
                  @input="onSearchInput"
                  @click.stop
                >
              </div>
              <div class="dropdown-list">
                <template v-if="type === 'SELL'">
                  <div
                    v-for="item in searchResults"
                    :key="item.symbol"
                    class="dropdown-item"
                    :class="{ selected: form.symbol === item.symbol }"
                    @click="onSelectStock(item)"
                  >
                    <span class="symbol">{{ item.symbol }}</span>
                    <span class="name">{{ item.name }}</span>
                    <span class="meta">{{ item.quantity }}股 / 成本{{ Number(item.avg_cost).toFixed(2) }}</span>
                  </div>
                </template>
                <template v-else>
                  <div
                    v-for="item in searchResults"
                    :key="item.symbol"
                    class="dropdown-item"
                    :class="{ selected: form.symbol === item.symbol }"
                    @click="onSelectStock(item)"
                  >
                    <span class="symbol">{{ item.symbol }}</span>
                    <span class="name">{{ item.name }}</span>
                    <span class="meta">{{ item.industry }}</span>
                  </div>
                </template>
                <div v-if="!searchResults.length" class="dropdown-empty">
                  {{ searchLoading ? '搜索中...' : '无结果' }}
                </div>
              </div>
            </div>
          </div>
        </div>
        <div class="form-grid">
          <div class="form-row">
            <label>交易日期</label>
            <input v-model="form.trade_date" type="date">
          </div>
          <div class="form-row">
            <label>成交价格</label>
            <input v-model="form.price" placeholder="元" type="number" step="0.01">
          </div>
        </div>
        <div class="form-row">
          <label>成交股数</label>
          <input v-model="form.quantity" placeholder="100股的整数倍" type="number" step="100">
        </div>
        <div class="form-grid">
          <div class="form-row">
            <label>印花税</label>
            <input v-model="form.stampTax" :placeholder="type === 'BUY' ? '买入不收' : '元'" type="number" step="0.01">
          </div>
          <div class="form-row">
            <label>过户费</label>
            <input v-model="form.transferFee" placeholder="元" type="number" step="0.01">
          </div>
        </div>
        <div class="form-grid">
          <div class="form-row">
            <label>手续费</label>
            <input v-model="form.commission" placeholder="元" type="number" step="0.01">
          </div>
          <div class="form-row">
            <label>合计费用</label>
            <input v-model="form.totalFee" placeholder="元" type="number" step="0.01" readonly>
          </div>
        </div>
        <div v-if="type === 'SELL'" class="form-grid">
          <div class="form-row">
            <label>分红</label>
            <input v-model="form.dividend" placeholder="元（可选）" type="number" step="0.01">
          </div>
        </div>
        <div class="form-row">
          <label>备注</label>
          <input v-model="form.remark" placeholder="可选" type="text">
        </div>
      </div>
      <div class="modal-footer">
        <button class="btn-link" @click="onClose">取消</button>
        <button class="btn-primary" :class="type.toLowerCase()" @click="onSubmit">
          {{ type === 'BUY' ? '确认买入' : '确认卖出' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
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
  width: 460px;
  min-height: 360px;
  max-width: 96vw;
  max-height: 96vh;
  box-shadow: var(--shadow-soft);
  display: flex;
  flex-direction: column;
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
  flex: 1;
  overflow: auto;
}

.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 16px;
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

    &:read-only {
      background: var(--bg-tertiary);
      color: var(--text-muted);
      cursor: not-allowed;
    }
  }
}

.stock-display {
  padding: 8px 10px;
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border: 1px solid var(--rule);
  border-radius: 6px;
  font-size: 13px;
}

.stock-select {
  position: relative;
}

.select-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  background: var(--bg-input);
  color: var(--text-primary);
  border: 1px solid var(--rule);
  border-radius: 6px;
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.2s;

  &:hover,
  &.active {
    border-color: var(--border-focus);
  }
}

.trigger-value {
  color: var(--text-primary);
}

.trigger-placeholder {
  color: var(--text-muted);
}

.trigger-arrow {
  color: var(--text-muted);
  font-size: 11px;
  margin-left: 8px;
}

.select-dropdown {
  position: absolute;
  top: calc(100% + 4px);
  left: 0;
  right: 0;
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 6px;
  box-shadow: var(--shadow-soft);
  z-index: 10;
  display: flex;
  flex-direction: column;
  max-height: 360px;
}

.dropdown-search {
  padding: 8px;
  border-bottom: 1px solid var(--rule);

  input {
    width: 100%;
    box-sizing: border-box;
    padding: 6px 8px;
    background: var(--bg-input);
    color: var(--text-primary);
    border: 1px solid var(--rule);
    border-radius: 4px;
    font-size: 12px;
    outline: none;

    &:focus {
      border-color: var(--border-focus);
    }
  }
}

.dropdown-list {
  overflow: auto;
  flex: 1;
}

.dropdown-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  cursor: pointer;
  font-size: 12px;
  border-bottom: 1px solid var(--rule);

  &:last-child {
    border-bottom: none;
  }

  &:hover,
  &.selected {
    background: var(--bg-tertiary);
  }

  .symbol {
    font-family: var(--font-mono);
    color: var(--text-primary);
    min-width: 80px;
  }

  .name {
    color: var(--text-secondary);
    flex: 1;
  }

  .meta {
    color: var(--text-muted);
    font-size: 11px;
  }
}

.dropdown-empty {
  padding: 12px;
  text-align: center;
  color: var(--text-muted);
  font-size: 12px;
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

.btn-primary {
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

  &.sell {
    background: var(--accent);

    &:hover {
      background: var(--accent-hover);
    }
  }
}

@media (max-width: 768px) {
  .modal-panel {
    width: 100%;
    max-width: 100vw;
    border-radius: 12px 12px 0 0;
    max-height: calc(92dvh - var(--safe-bottom));
    padding-bottom: var(--safe-bottom);
    position: fixed;
    bottom: 0;
    left: 0;
    right: 0;
  }

  .form-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .form-row input {
    width: 100%;
    min-width: 0;
    box-sizing: border-box;
  }

  .modal-footer {
    flex-direction: row;

    button {
      flex: 1;
      width: auto;
      min-height: var(--touch-target);
    }
  }

  .select-dropdown {
    max-height: min(240px, 32dvh);
  }

  .dropdown-list {
    min-height: 0;
  }
}
</style>
