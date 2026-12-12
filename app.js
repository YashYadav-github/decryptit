const form = document.querySelector('form');
const code = document.querySelector('#code');
const status = document.querySelector('#status');
const progress = document.querySelector('#progress');
const decryptProgress = document.querySelector('#decrypt-progress');
const videoBox = document.querySelector('#video-box');
const cover = document.querySelector('#video-cover');
const player = document.querySelector('video');
const wrongCode = document.querySelector('#wrong-code');
const correctSound = document.querySelector('#correct-sound');
const wrongSound = document.querySelector('#wrong-sound');
const continueSound = document.querySelector('#continue-sound');
const submit = form.querySelector('button');
let playbackUrl;

document.querySelector('#open-decoder').addEventListener('click', () => {
  document.querySelector('#intro').hidden = true;
  document.querySelector('main').hidden = false;
  code.focus();
});

cover.addEventListener('click', () => {
  cover.hidden = true;
  player.controls = true;
  player.play().catch(() => {
    status.textContent = 'Press play to continue.';
  });
});

function fromHex(hex) {
  return Uint8Array.from(hex.match(/../g), byte => Number.parseInt(byte, 16));
}

async function fetchAsset(path, options) {
  const response = await fetch(new URL(path, document.baseURI), options);
  if (!response.ok) throw new Error('One of the video files is missing. Try again in a bit.');
  return response;
}

async function puzzleKey(digits, manifest) {
  if (!globalThis.crypto?.subtle) throw new Error('Open this page through the HTTPS site link.');
  const material = await crypto.subtle.importKey(
    'raw', new TextEncoder().encode(digits), 'PBKDF2', false, ['deriveKey'],
  );
  return crypto.subtle.deriveKey(
    { name: 'PBKDF2', hash: 'SHA-256', salt: fromHex(manifest.salt), iterations: manifest.iterations },
    material, { name: 'AES-GCM', length: 256 }, false, ['decrypt'],
  );
}

function unlock(key, iv, bytes) {
  return crypto.subtle.decrypt({ name: 'AES-GCM', iv: fromHex(iv) }, key, bytes);
}

function warnBeforeLeaving(event) {
  event.preventDefault();
  event.returnValue = true;
}

function playFeedback(sound) {
  sound.currentTime = 0;
  sound.play().catch(() => {});
}

wrongCode.querySelector('button[value="yes"]').addEventListener('click', () => playFeedback(continueSound));

function confirmWrongCode() {
  status.textContent = '';
  wrongCode.returnValue = 'cancel';
  const answer = new Promise(resolve => {
    wrongCode.addEventListener('close', () => resolve(wrongCode.returnValue === 'yes'), { once: true });
  });
  wrongCode.showModal();
  return answer;
}

async function readPart(response, size, onBytes) {
  if (!response.body || !size) {
    const bytes = await response.arrayBuffer();
    onBytes(bytes.byteLength);
    return bytes;
  }

  const bytes = new Uint8Array(size);
  const reader = response.body.getReader();
  let offset = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (offset + value.byteLength > size) {
        await reader.cancel();
        throw new Error('A video part has an unexpected size. Try reloading.');
      }
      bytes.set(value, offset);
      offset += value.byteLength;
      onBytes(value.byteLength);
    }
  } finally {
    reader.releaseLock();
  }
  if (offset !== size) throw new Error('A video part did not finish loading. Try again.');
  return bytes.buffer;
}

function formatTime(seconds) {
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

async function loadVideo(parts, type, key) {
  progress.hidden = false;
  window.addEventListener('beforeunload', warnBeforeLeaving);
  const pieces = [];
  const total = parts.every(part => part.bytes) ? parts.reduce((sum, part) => sum + part.bytes, 0) : 0;
  const started = performance.now();
  let received = 0;

  function updateProgress() {
    const fraction = Math.min(1, total ? received / total : pieces.length / parts.length);
    const elapsed = (performance.now() - started) / 1_000;
    let estimate = 'estimating time…';
    if (fraction >= 1) {
      estimate = 'finishing…';
    } else if (fraction > 0 && elapsed >= 0.5) {
      estimate = `est. time: ${formatTime(Math.ceil(elapsed * (1 - fraction) / fraction))}`;
    }
    progress.value = fraction * 100;
    const message = `Loading video… ${Math.floor(progress.value)}% (${estimate})`;
    if (status.textContent !== message) status.textContent = message;
  }

  updateProgress();
  const timer = setInterval(updateProgress, 300);
  try {
    for (const part of parts) {
      const response = await fetchAsset(`./media/${part.file}`);
      const bytes = await readPart(response, part.bytes, count => { received += count; });
      pieces.push(key ? await unlock(key, part.iv, bytes) : bytes);
      updateProgress();
    }
    return new Blob(pieces, { type });
  } finally {
    clearInterval(timer);
  }
}

function showVideo(video, covered) {
  playbackUrl = URL.createObjectURL(video);
  player.controls = !covered;
  player.src = playbackUrl;
  cover.hidden = !covered;
  videoBox.hidden = false;
  status.textContent = covered ? 'Playback ready.' : 'Scrambled video.';
  if (covered) cover.focus();
}

function waitForReveal() {
  const seconds = 30 + Math.floor(Math.random() * 11);
  const duration = seconds * 1_000;
  const start = performance.now();
  decryptProgress.value = 0;
  decryptProgress.hidden = false;

  return new Promise(resolve => {
    function tick() {
      const elapsed = performance.now() - start;
      decryptProgress.value = Math.min(100, 100 * elapsed / duration);
      if (elapsed >= duration) {
        clearInterval(timer);
        resolve();
        return;
      }
      const remaining = Math.ceil((duration - elapsed) / 1_000);
      const estimate = Math.min(seconds, remaining + (Math.random() < 0.15 ? 1 : 0));
      status.textContent = `Decrypting… (est. time: ${estimate}s)`;
    }
    const timer = setInterval(tick, 450);
    tick();
  });
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const digits = code.value;
  if (!/^[0-9]{5}$/.test(digits)) {
    status.textContent = 'Enter a five-digit code.';
    status.setAttribute('data-error', '');
    code.focus();
    return;
  }
  player.pause();
  videoBox.hidden = true;
  player.removeAttribute('src');
  player.load();
  if (playbackUrl) {
    URL.revokeObjectURL(playbackUrl);
    playbackUrl = undefined;
  }
  status.textContent = 'Checking code…';
  status.removeAttribute('data-error');
  submit.disabled = true;
  try {
    const manifest = await (await fetchAsset('./media/puzzle.json', { cache: 'no-cache' })).json();
    const key = await puzzleKey(digits, manifest);
    try {
      await unlock(key, manifest.check.iv, fromHex(manifest.check.ciphertext));
    } catch (error) {
      if (error.name !== 'OperationError') throw error;
      playFeedback(wrongSound);
      if (await confirmWrongCode()) {
        const video = await loadVideo(manifest.scrambled.parts, manifest.scrambled.type);
        showVideo(video, false);
      }
      return;
    }
    playFeedback(correctSound);
    const video = await loadVideo(manifest.parts, 'video/mp4', key);
    await waitForReveal();
    showVideo(video, true);
  } catch (error) {
    status.textContent = error.message || 'Could not load the video.';
    status.setAttribute('data-error', '');
  } finally {
    window.removeEventListener('beforeunload', warnBeforeLeaving);
    progress.hidden = true;
    decryptProgress.hidden = true;
    submit.disabled = false;
  }
});
