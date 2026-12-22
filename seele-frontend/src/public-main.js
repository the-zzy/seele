import { createApp } from 'vue'
import PublicApp from './PublicApp.vue'
import 'vant/es/style/base.css'
import '@/styles/vant-theme.scss'
import '@/styles/global.scss'

createApp(PublicApp).mount('#app')
