const intro = document.querySelector('#intro');
const main = document.querySelector('main');
const form = document.querySelector('form');
const link = document.querySelector('#link');
const code = document.querySelector('#code');
const button = form.querySelector('button');
const status = document.querySelector('#status');
const waitNote = document.querySelector('#wait-note');
const progress = document.querySelector('#progress');
const video = document.querySelector('video');
const configuredApi = document.querySelector('meta[name="decoder-api"]').content;
const local = ['localhost', '127.0.0.1'].includes(location.hostname);
const apiOrigin = configuredApi || (local ? location.origin : '');
const storageKey = configuredApi
  ? `video-decoder-job:${location.pathname}:${configuredApi}` : 'video-decoder-job';

function apiUrl(path) {
  return new URL(path, apiOrigin).href;
}

async function apiRequest(path, options) {
  try {
    const response = await fetch(apiUrl(path), options);
    return [response, await response.json()];
  } catch {
    throw new Error('Could not reach the decoder server. Try again in a bit.');
  }
}

function readJob() {
  try {
    const job = JSON.parse(sessionStorage.getItem(storageKey));
    return job && /^\/job\/[0-9a-f]{24}$/.test(job.path) ? job : null;
  } catch {
    return null;
  }
}

let savedJob = readJob();

function remember(job) {
  savedJob = job;
  try {
    if (job) sessionStorage.setItem(storageKey, JSON.stringify(job));
    else sessionStorage.removeItem(storageKey);
  } catch {
    // Continue in this tab if session storage is unavailable.
  }
}

function warnBeforeLeaving(event) {
  event.preventDefault();
  event.returnValue = true;
}

function busy(active) {
  for (const control of [link, code, button]) control.disabled = active;
  if (active) window.addEventListener('beforeunload', warnBeforeLeaving);
  else window.removeEventListener('beforeunload', warnBeforeLeaving);
}

function showProgress(value) {
  progress.hidden = false;
  if (Number.isFinite(value)) progress.value = value;
  else progress.removeAttribute('value');
}

async function start(payload) {
  const [response, data] = await apiRequest('/decode', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  if (data.confirm_wrong) {
    return window.confirm(data.message) ? start({ ...payload, confirm_wrong: true }) : null;
  }
  if (!response.ok) throw new Error(data.message || 'Decoding failed.');
  return data.status_url;
}

async function watch(path) {
  for (;;) {
    const [response, job] = await apiRequest(path);
    if (!response.ok || job.state === 'error') throw new Error(job.message || 'Decoding failed.');
    status.textContent = job.message;
    showProgress(job.progress);
    if (job.state === 'ready') {
      remember({ path, active: false });
      waitNote.hidden = true;
      if (configuredApi) video.crossOrigin = 'anonymous';
      video.src = apiUrl(job.url);
      video.hidden = false;
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 1200));
  }
}

function showError(error) {
  remember(null);
  status.textContent = error.message;
  status.setAttribute('data-error', '');
  waitNote.hidden = true;
  progress.hidden = true;
}

if (savedJob?.active) busy(true);

document.querySelector('#open-decoder').addEventListener('click', async () => {
  intro.hidden = true;
  main.hidden = false;
  if (!apiOrigin) {
    button.disabled = true;
    showError(new Error('The decoder server hasn’t been connected yet.'));
    return;
  }
  if (!savedJob) {
    link.focus();
    return;
  }
  busy(true);
  waitNote.hidden = !savedJob.active;
  status.textContent = 'Opening your last decode…';
  try {
    await watch(savedJob.path);
  } catch (error) {
    showError(error);
  } finally {
    busy(false);
  }
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (!apiOrigin) return;
  const payload = { url: link.value, code: code.value };
  video.hidden = true;
  video.removeAttribute('src');
  video.load();
  progress.hidden = true;
  waitNote.hidden = true;
  status.removeAttribute('data-error');
  status.textContent = 'Checking code…';
  busy(true);
  try {
    const path = await start(payload);
    if (!path) {
      status.textContent = '';
      return;
    }
    remember({ path, active: true });
    waitNote.hidden = false;
    showProgress(null);
    await watch(path);
  } catch (error) {
    showError(error);
  } finally {
    busy(false);
  }
});
