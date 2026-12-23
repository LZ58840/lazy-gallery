import { mount } from 'svelte'
import './app.css'
import App from './App.svelte'
import { startStatus } from './lib/status'
import { startRouter } from './router'

startRouter()
startStatus()
mount(App, { target: document.getElementById('app')! })
