import { createApp } from 'vue'
import App from './App.vue'
import './style.css'
import './computers.css'
import './agents.css'

// A render error would otherwise leave a blank page with no hint of the cause.
function showError(err) {
  let box = document.getElementById('fatal')
  if (!box) {
    box = document.createElement('pre')
    box.id = 'fatal'
    box.className = 'error-text'
    box.style.margin = '12px 20px'
    document.body.prepend(box)
  }
  box.textContent += `${err?.stack || err}\n`
}

const app = createApp(App)
app.config.errorHandler = (err) => {
  console.error(err)
  showError(err)
}
window.addEventListener('unhandledrejection', (e) => showError(e.reason))
app.mount('#app')
