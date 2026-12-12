const form = document.querySelector('form');
const code = document.querySelector('#code');
const status = document.querySelector('#status');
const progress = document.querySelector('#progress');
const player = document.querySelector('video');
const submit = form.querySelector('button');
let playbackUrl;

document.querySelector('#open-decoder').addEventListener('click', () => {
  document.querySelector('#intro').hidden = true;
  document.querySelector('main').hidden = false;
  code.focus();
});

function fromHex(hex) {
  return Uint8Array.from(hex.match(/../g), byte => Number.parseInt(byte, 16));
}

async function fetchAsset(path) {
  const response = await fetch(new URL(path, document.baseURI));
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

function showVideo(url, message) {
  player.src = url;
  player.hidden = false;
  status.textContent = message;
}

function warnBeforeLeaving(event) {
  event.preventDefault();
  event.returnValue = true;
}

async function playParts(parts, type, message, key) {
  status.textContent = 'Loading video…';
  progress.value = 0;
  progress.hidden = false;
  window.addEventListener('beforeunload', warnBeforeLeaving);
  const pieces = [];
  for (const part of parts) {
    const response = await fetchAsset(`./media/${part.file}`);
    const bytes = await response.arrayBuffer();
    pieces.push(key ? await unlock(key, part.iv, bytes) : bytes);
    progress.value = 100 * pieces.length / parts.length;
  }
  playbackUrl = URL.createObjectURL(new Blob(pieces, { type }));
  showVideo(playbackUrl, message);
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
  player.hidden = true;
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
    const manifest = await (await fetchAsset('./media/puzzle.json')).json();
    const key = await puzzleKey(digits, manifest);
    try {
      await unlock(key, manifest.check.iv, fromHex(manifest.check.ciphertext));
    } catch (error) {
      if (error.name !== 'OperationError') throw error;
      const proceed = window.confirm(
        'This code is wrong. Do you wish to waste time and still proceed?\n\n(Find the real code hint in the pinned comment.)',
      );
      if (proceed) await playParts(manifest.scrambled.parts, manifest.scrambled.type, 'Scrambled video.');
      else status.textContent = '';
      return;
    }
    await playParts(manifest.parts, 'video/mp4', 'Playback ready.', key);
  } catch (error) {
    status.textContent = error.message || 'Could not load the video.';
    status.setAttribute('data-error', '');
  } finally {
    window.removeEventListener('beforeunload', warnBeforeLeaving);
    progress.hidden = true;
    submit.disabled = false;
  }
});
