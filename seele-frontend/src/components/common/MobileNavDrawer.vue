<template>
  <Popup
    v-model:show="visible"
    position="left"
    class="mobile-nav-drawer"
    :style="{ width: '78%', maxWidth: '320px' }"
    overlay
    close-on-click-overlay
    lock-scroll
  >
    <div class="drawer-header">
      <span class="drawer-wordmark">Seele</span>
      <button class="drawer-close" @click="close">
        <span>✕</span>
      </button>
    </div>

    <div class="drawer-body">
      <template v-for="item in items" :key="item.key || item.path">
        <!-- 单项 -->
        <router-link
          v-if="item.type === 'single'"
          :to="item.path"
          class="drawer-link"
          :class="{ active: isActive(item.path) }"
          @click="close"
        >
          <span class="drawer-num">{{ item.number }}</span>
          <span class="link-title">{{ item.name }}</span>
        </router-link>

        <!-- 分组 -->
        <div v-else class="drawer-group">
          <div class="group-head">
            <span class="drawer-num">{{ item.groupNumber }}</span>
            <span class="group-title">{{ item.name }}</span>
          </div>
          <template v-if="item.sections">
            <div v-for="section in item.sections" :key="section.name" class="drawer-section">
              <router-link
                v-if="section.direct"
                :to="section.children[0].path"
                class="drawer-link child-link"
                :class="{ active: isActive(section.children[0].path) }"
                @click="close"
              >
                <span class="drawer-num">{{ section.children[0].number }}</span>
                <span class="link-title">{{ section.name }}</span>
              </router-link>
              <template v-else>
                <div class="drawer-section-title">{{ section.name }}</div>
                <router-link
                  v-for="child in section.children"
                  :key="child.path"
                  :to="child.path"
                  class="drawer-link child-link"
                  :class="{ active: isActive(child.path) }"
                  @click="close"
                >
                  <span class="drawer-num">{{ child.number }}</span>
                  <span class="link-title">{{ child.name }}</span>
                </router-link>
              </template>
            </div>
          </template>
          <template v-else>
            <router-link
              v-for="child in item.children"
              :key="child.path"
              :to="child.path"
              class="drawer-link child-link"
              :class="{ active: isActive(child.path) }"
              @click="close"
            >
              <span class="drawer-num">{{ child.number }}</span>
              <span class="link-title">{{ child.name }}</span>
            </router-link>
          </template>
        </div>
      </template>
    </div>
  </Popup>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { Popup } from 'vant'

const props = defineProps({
  modelValue: Boolean,
  items: { type: Array, default: () => [] }
})

const emit = defineEmits(['update:modelValue'])

const route = useRoute()

const visible = computed({
  get: () => props.modelValue,
  set: (val) => emit('update:modelValue', val)
})

function close () {
  visible.value = false
}

function isActive (path) {
  if (route.path === path) return true
  if (path === '/boards') return route.path.startsWith('/boards/')
  if (path === '/stock-basic') return route.path.startsWith('/kline/')
  if (path === '/financial') return route.path.startsWith('/financial/')
  return false
}
</script>

<style scoped lang="scss">
.mobile-nav-drawer {
  background: var(--bg-primary);
  display: flex;
  flex-direction: column;
  height: 100%;
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: calc(18px + var(--safe-top, 0px)) var(--page-pad-x) 18px;
  border-bottom: 1px solid var(--rule);
  flex-shrink: 0;
}

.drawer-wordmark {
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
}

.drawer-close {
  background: transparent;
  border: 1px solid var(--rule);
  border-radius: 6px;
  color: var(--text-muted);
  font-size: 16px;
  cursor: pointer;
  width: 44px;
  min-width: 44px;
  height: 44px;
  min-height: 44px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.2s;

  &:hover {
    border-color: var(--text-faint);
    color: var(--text-primary);
  }
}

.drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 0 calc(12px + var(--safe-bottom, 0px));
}

.drawer-group {
  margin-bottom: 18px;

  &:last-child {
    margin-bottom: 0;
  }
}

.drawer-section + .drawer-section {
  margin-top: 8px;
}

.drawer-section-title {
  padding: 8px var(--page-pad-x) 3px;
  margin-left: 14px;
  color: var(--text-faint);
  font-family: var(--font-body);
  font-size: 11px;
  font-weight: 600;
}

.group-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 10px var(--page-pad-x) 6px;
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--text-faint);

  .group-title {
    flex: 1;
  }
}

.drawer-num {
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--text-faint);
  flex-shrink: 0;
}

.drawer-link {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px var(--page-pad-x);
  text-decoration: none;
  color: var(--text-secondary);
  font-family: var(--font-body);
  font-size: 15px;
  font-weight: 500;
  line-height: 1.3;
  transition: color 0.15s, background 0.15s;
  position: relative;

  &.child-link {
    padding-left: calc(var(--page-pad-x) + 14px);
    font-size: 14px;
    font-weight: 400;
    color: var(--text-muted);
  }

  &.active {
    color: var(--text-primary);
    background: var(--accent-subtle);

    &::before {
      content: '';
      position: absolute;
      left: 0;
      top: 8px;
      bottom: 8px;
      width: 3px;
      background: var(--accent);
      border-radius: 0 3px 3px 0;
    }
  }

  &:active {
    background: var(--bg-tertiary);
  }
}

.link-title {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

</style>
