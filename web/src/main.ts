import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import {
  ElAlert, ElButton, ElInput, ElLoading, ElOption, ElProgress, ElSelect, ElTable, ElTableColumn,
} from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import './style.css'

const router = createRouter({
  history: createWebHashHistory(),
  routes: ['overview', 'users', 'personas', 'tasks', 'usage', 'events', 'login']
    .map((name) => ({ path: '/' + name, name, component: { template: '<span />' } }))
    .concat([{ path: '/', name: 'home', component: { template: '<span />' } }]),
})
const app = createApp(App).use(router).directive('loading', ElLoading.directive)
for (const component of [ElAlert, ElButton, ElInput, ElOption, ElProgress, ElSelect, ElTable, ElTableColumn]) {
  app.component(component.name!, component)
}
app.mount('#app')
