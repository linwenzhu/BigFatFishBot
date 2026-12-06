import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import {
  ElAlert, ElButton, ElCheckbox, ElDialog, ElForm, ElFormItem, ElInput, ElInputNumber, ElLoading, ElOption, ElProgress, ElSelect, ElSwitch, ElTable, ElTableColumn,
} from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import './style.css'

const router = createRouter({
  history: createWebHashHistory(),
  routes: ['overview', 'channels', 'users', 'personas', 'tasks', 'usage', 'models', 'runtime', 'quality', 'daily-writing', 'events', 'login']
    .map((name) => ({ path: '/' + name, name, component: { template: '<span />' } }))
    .concat([{ path: '/', name: 'home', component: { template: '<span />' } }]),
})
const app = createApp(App).use(router).directive('loading', ElLoading.directive)
const components = [
  ElAlert, ElButton, ElCheckbox, ElDialog, ElForm, ElFormItem, ElInput, ElInputNumber, ElOption,
  ElProgress, ElSelect, ElSwitch, ElTable, ElTableColumn,
]
for (const component of components) {
  app.component(component.name!, component)
}
app.mount('#app')
