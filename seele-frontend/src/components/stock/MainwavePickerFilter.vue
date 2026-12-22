<script setup>
import { ref } from 'vue'

const props = defineProps({
  modelValue: { type: Object, default: () => ({}) },
  showSymbol: { type: Boolean, default: true },
  showName: { type: Boolean, default: true },
  showTradeDate: { type: Boolean, default: true },
  showMarketCap: { type: Boolean, default: true },
  showClose: { type: Boolean, default: true },
  showTurnover: { type: Boolean, default: true },
  showAmount: { type: Boolean, default: true },
  showMaBull: { type: Boolean, default: true },
  showTurnoverMax: { type: Boolean, default: false },
  showMa60Above: { type: Boolean, default: false }
})

const emit = defineEmits(['update:modelValue', 'search', 'reset'])

const collapsed = ref(true)

function toggleCollapsed () {
  collapsed.value = !collapsed.value
}

function updateField (key, value) {
  emit('update:modelValue', { ...props.modelValue, [key]: value })
}

function onNumInput (key, raw) {
  updateField(key, raw === '' ? null : Number(raw))
}

function onSearch () {
  emit('search')
}

function onReset () {
  emit('reset')
}
</script>

<template>
  <div class="filter-section" :class="{ collapsed }">
    <div
      class="filter-head"
      role="button"
      tabindex="0"
      @click="toggleCollapsed"
      @keyup.enter="toggleCollapsed"
    >
      <span class="filter-head-label">筛选条件</span>
      <span class="filter-head-toggle">
        <span class="filter-head-text">{{ collapsed ? '展开' : '收起' }}</span>
        <span class="chevron" :class="{ open: !collapsed }">▾</span>
      </span>
    </div>
    <label v-if="showName" class="field">
      <span class="field-label">名称</span>
      <input
        :value="modelValue.name"
        @input="updateField('name', $event.target.value)"
        type="text"
        placeholder="输入名称"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showTradeDate" class="field">
      <span class="field-label">交易日</span>
      <input
        :value="modelValue.tradeDate"
        @change="updateField('tradeDate', $event.target.value); onSearch()"
        type="date"
      />
    </label>
    <label v-if="showMarketCap" class="field">
      <span class="field-label">市值≥(亿)</span>
      <input
        :value="modelValue.floatMarketCapMin"
        @input="updateField('floatMarketCapMin', Number($event.target.value))"
        type="number"
        placeholder="200"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showClose" class="field">
      <span class="field-label">股价≤(元)</span>
      <input
        :value="modelValue.closeMax"
        @input="updateField('closeMax', Number($event.target.value))"
        type="number"
        placeholder="300"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showTurnover" class="field">
      <span class="field-label">换手≥(%)</span>
      <input
        :value="modelValue.avgTurnoverMin ?? ''"
        @input="onNumInput('avgTurnoverMin', $event.target.value)"
        type="number"
        placeholder="不限"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showTurnoverMax" class="field">
      <span class="field-label">换手≤(%)</span>
      <input
        :value="modelValue.avgTurnoverMax ?? ''"
        @input="onNumInput('avgTurnoverMax', $event.target.value)"
        type="number"
        step="0.1"
        placeholder="1.5"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showAmount" class="field">
      <span class="field-label">成交额≥(亿)</span>
      <input
        :value="modelValue.avgAmountMin"
        @input="updateField('avgAmountMin', Number($event.target.value))"
        type="number"
        placeholder="2"
        @keyup.enter="onSearch"
      />
    </label>
    <label v-if="showMaBull" class="field checkbox-field">
      <span class="field-label">均线多头</span>
      <input
        :checked="modelValue.maBull"
        @change="updateField('maBull', $event.target.checked); onSearch()"
        type="checkbox"
      />
    </label>
    <label v-if="showMa60Above" class="field checkbox-field">
      <span class="field-label">MA60上方</span>
      <input
        :checked="modelValue.closeAboveMa60"
        @change="updateField('closeAboveMa60', $event.target.checked); onSearch()"
        type="checkbox"
      />
    </label>
    <div class="filter-actions">
      <button class="btn-link" @click="onReset">重置</button>
      <button class="btn-primary" @click="onSearch">检索</button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.filter-section {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 10px;
  background: var(--bg-secondary);
  border: 1px solid var(--rule);
  border-radius: 6px;
  margin-bottom: 10px;
}

.filter-head {
  display: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  user-select: none;

  .filter-head-label {
    font-family: var(--font-mono);
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.12em;
    color: var(--text-secondary);
  }

  .filter-head-toggle {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-family: var(--font-mono);
    font-size: 10px;
    color: var(--text-muted);
  }

  .chevron {
    display: inline-block;
    transition: transform 0.2s ease;
    font-size: 11px;
  }

  .chevron.open {
    transform: rotate(180deg);
  }
}

.field {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1 1 140px;

  &.checkbox-field {
    gap: 6px;
    cursor: pointer;
    flex: 0 0 auto;

    input[type='checkbox'] {
      width: 14px;
      height: 14px;
      accent-color: var(--accent);
      cursor: pointer;
    }

    .field-label {
      width: auto;
    }
  }

  .field-label {
    font-size: 11px;
    font-weight: 500;
    color: var(--text-secondary);
    white-space: nowrap;
    flex-shrink: 0;
    width: auto;
    text-align: right;
  }

  input {
    flex: 1;
    width: 0;
    padding: 5px 10px;
    background: var(--bg-input);
    border: 1px solid var(--rule);
    border-radius: 5px;
    font-family: var(--font-mono);
    font-size: 12px;
    color: var(--text-primary);
    transition: border-color 0.2s;
    min-width: 0;

    &:focus {
      outline: none;
      border-color: var(--border-focus);
    }

    &::placeholder {
      color: var(--text-muted);
    }
  }
}

.filter-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex: 0 0 auto;
  margin-left: auto;
}

.btn-primary {
  padding: 5px 14px;
  background: var(--accent);
  color: white;
  border: none;
  border-radius: 5px;
  cursor: pointer;
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  transition: background 0.2s;

  &:hover { background: var(--accent-hover); }
}

.btn-link {
  background: transparent;
  border: none;
  cursor: pointer;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
  padding: 5px 10px;
  border-radius: 5px;
  transition: all 0.2s;

  &:hover {
    color: var(--text-primary);
    background: var(--bg-tertiary);
  }
}

@media (max-width: 768px) {
  .filter-section {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    align-items: stretch;
  }

  .filter-head {
    display: flex;
    grid-column: 1 / -1;
    min-height: var(--touch-target);
    padding: 2px 2px 0;
  }

  .filter-section.collapsed {
    gap: 0;
    padding: 4px 12px;

    .field,
    .filter-actions {
      display: none;
    }
  }

  .field {
    flex-direction: column;
    align-items: stretch;
    gap: 5px;
    flex: 1 1 auto;
    min-width: 0;

    .field-label {
      width: auto;
      text-align: left;
    }

    input {
      width: 100%;
      box-sizing: border-box;
      padding: 8px 10px;
      font-size: 13px;
    }
  }

  .field.checkbox-field {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 2px 2px 0;

    input[type='checkbox'] {
      width: 18px;
      height: 18px;
    }
  }

  .filter-actions {
    grid-column: 1 / -1;
    justify-content: stretch;
    width: 100%;
    margin-left: 0;
    gap: 10px;

    button {
      flex: 1;
      min-height: var(--touch-target);
    }
  }
}
</style>
