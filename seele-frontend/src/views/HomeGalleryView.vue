<template>
  <div class="home-gallery">
    <div class="home-topbar">
      <div class="home-brand-block">
        <div class="home-brand">Seele</div>
        <div class="home-tagline">收集所见，留住片刻。</div>
      </div>
      <div v-if="showManagement" class="home-actions">
        <button v-if="!loggedIn" class="home-btn primary" @click="$emit('open-auth')">
          管理入口
        </button>
        <template v-else>
          <button class="home-btn primary" @click="$emit('enter-workspace')">
            进入我的空间
          </button>
          <button class="home-btn ghost" @click="$emit('logout')">
            退出
          </button>
        </template>
      </div>
    </div>

    <div v-if="loading" class="home-state">加载中…</div>
    <div v-else-if="images.length === 0" class="home-state">影像还在整理中</div>
    <div v-else class="home-masonry">
      <div
        v-for="img in images"
        :key="img.id"
        class="home-item"
        @click="openPreview(img)"
      >
        <img :src="thumbUrl(img.url_path, 800)" alt="影像" loading="lazy">
      </div>
    </div>

    <VanImagePreview
      v-model:show="previewVisible"
      :images="previewImages"
      :start-position="previewStart"
      :loop="false"
      closeable
    />

    <!-- 备案号 -->
    <div class="beian-bar">
      <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener">桂ICP备2023008226号-1</a>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { ImagePreview as VanImagePreview } from 'vant'
import { galleryApi } from '@/api/gallery'

defineProps({
  loggedIn: { type: Boolean, default: false },
  showManagement: { type: Boolean, default: true }
})

defineEmits(['open-auth', 'enter-workspace', 'logout'])

const images = ref([])
const loading = ref(true)
const previewVisible = ref(false)
const previewStart = ref(0)

const previewImages = computed(() => images.value.map(img => thumbUrl(img.url_path, 1600)))

function thumbUrl (url, width) {
  if (!url) return ''
  const [base, query] = url.split('?')
  return `${base}?imageView2/2/w/${width}${query ? '&' + query : ''}`
}

async function loadImages () {
  try {
    images.value = await galleryApi.getPublicList()
  } catch (err) {
    console.error('加载图库失败:', err)
  } finally {
    loading.value = false
  }
}

function openPreview (img) {
  const idx = images.value.indexOf(img)
  previewStart.value = idx >= 0 ? idx : 0
  previewVisible.value = true
}

onMounted(() => {
  loadImages()
})
</script>

<style lang="scss" scoped>
.home-gallery {
  position: fixed;
  inset: 0;
  background: var(--bg-primary);
  overflow-y: auto;
  z-index: 1;
}

.home-topbar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 24px;
  background: linear-gradient(to bottom, rgba(0,0,0,0.4) 0%, transparent 100%);
  pointer-events: none;

  > * {
    pointer-events: auto;
  }
}

.home-brand {
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  color: #fff;
  text-shadow: 0 1px 4px rgba(0,0,0,0.5);
  letter-spacing: -0.01em;
}

.home-tagline {
  margin-top: 3px;
  color: rgba(255, 255, 255, 0.85);
  font-size: 11px;
  letter-spacing: 0.08em;
  text-shadow: 0 1px 4px rgba(0, 0, 0, 0.5);
}

.home-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.home-btn {
  padding: 8px 18px;
  border-radius: 6px;
  font-family: var(--font-body);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.2s;
  border: none;

  &.primary {
    background: var(--accent);
    color: #fff;

    &:hover {
      opacity: 0.9;
      transform: translateY(-1px);
    }
  }

  &.ghost {
    background: rgba(255,255,255,0.1);
    color: #fff;
    border: 1px solid rgba(255,255,255,0.2);
    backdrop-filter: blur(4px);

    &:hover {
      background: rgba(255,255,255,0.18);
    }
  }
}

.home-masonry {
  column-count: 3;
  column-gap: 6px;
  padding: 6px;
  padding-top: calc(64px + var(--safe-top, 0px));
}

.home-item {
  break-inside: avoid;
  margin-bottom: 6px;
  border-radius: 4px;
  overflow: hidden;
  cursor: zoom-in;
  touch-action: manipulation;
  transition: transform 0.15s ease, box-shadow 0.15s ease, opacity 0.15s ease;

  img {
    width: 100%;
    height: auto;
    display: block;
  }

  &:active {
    opacity: 0.85;
  }

  @media (hover: hover) {
    &:hover {
      transform: scale(1.01);
      box-shadow: 0 6px 20px rgba(0,0,0,0.3);
    }
  }
}

.home-state {
  text-align: center;
  padding: 120px 20px;
  color: var(--text-faint);
  font-size: 14px;
}

@media (max-width: 1200px) {
  .home-masonry {
    column-count: 2;
  }
}

@media (max-width: 700px) {
  .home-masonry {
    column-count: 1;
  }
}

@media (max-width: 768px) {
  .home-topbar {
    padding: 12px 16px;
  }

  .home-btn {
    min-height: var(--touch-target);
    padding: 8px 14px;
  }
}

.beian-bar {
  position: fixed;
  bottom: 0;
  left: 0;
  right: 0;
  z-index: 50;
  text-align: center;
  padding: 8px 0;
  font-size: 12px;
  color: var(--text-faint);
  background: linear-gradient(to top, rgba(0,0,0,0.5) 0%, transparent 100%);
  pointer-events: none;

  a {
    color: var(--text-faint);
    text-decoration: none;
    pointer-events: auto;
    transition: color 0.2s;

    &:hover {
      color: var(--text-secondary);
    }
  }
}
</style>
