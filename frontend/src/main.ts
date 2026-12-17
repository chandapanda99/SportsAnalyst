import '@fontsource-variable/inter/opsz.css';
import './style.css';
import './workbench.css';
import { mount } from 'svelte';
import App from './App.svelte';

mount(App, { target: document.getElementById('app')! });
