const alias = document.querySelector('#alias');
const capture = document.querySelector('#capture');
const status = document.querySelector('#status');
const phaseIndicator = document.querySelector('#phase');
const age = document.querySelector('#sample-age');
const summary = document.querySelector('#summary');
const names = ['gpu', 'ram', 'ssd'];
const canvases = names.map(name => document.getElementById(`${name}-grid`));
const buckets = document.querySelector('.buckets');
const sections = canvases.map(canvas => canvas.closest('.bucket'));
const pipeSvg = buckets.querySelector('.pipe-network');
const svgNamespace = 'http://www.w3.org/2000/svg';
const viewer = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
const captureMode = document.body.dataset.detail === 'true' ? 'detailed' : 'overview';
document.querySelector('#detailed-link').hidden = document.body.dataset.detail === 'true';

let previous = null;
let heat = [];
let currentAlias = '';
let mode = 'off';
let animationEpoch = 0;
const activeParticles = new Set();

function showPhase(value) {
  const phase = ['prefill', 'decode', 'idle'].includes(value) ? value : 'off';
  phaseIndicator.dataset.phase = phase;
  phaseIndicator.textContent = `Phase: ${phase === 'off' ? 'Off' : phase[0].toUpperCase() + phase.slice(1)}`;
}

function clearAnimations() {
  animationEpoch++;
  for (const pixel of activeParticles) pixel.remove();
  activeParticles.clear();
  pipeSvg.querySelectorAll('.flow-pixel').forEach(pixel => pixel.remove());
  for (const pipe of pipeSvg.querySelectorAll('.pipe')) {
    pipe.dataset.moving = 'false';
    pipe.querySelector('[data-count]').textContent = '0';
  }
}

function bucketBounds(index, container) {
  const box = sections[index].getBoundingClientRect();
  return {left: box.left - container.left, right: box.right - container.left,
    top: box.top - container.top, bottom: box.bottom - container.top,
    middle: (box.top + box.bottom) / 2 - container.top};
}

function pipeAnchor(index, other, bounds) {
  const box = bounds[index];
  if (index !== 1) return box.middle;
  // Give each short pipe its own connection on the RAM bucket's right edge.
  return box.top + (box.bottom - box.top) * (other === 0 ? .28 : .72);
}

function pipeRoute(from, to, bounds) {
  const side = Math.abs(from - to) === 2 ? 'left' : 'right';
  const outside = side === 'left'
    ? Math.min(...bounds.map(box => box.left)) - 42
    : Math.max(...bounds.map(box => box.right)) + 42;
  const start = side === 'left' ? bounds[from].left : bounds[from].right;
  const end = side === 'left' ? bounds[to].left : bounds[to].right;
  return {side, outside, start, end,
    firstY: pipeAnchor(from, to, bounds), lastY: pipeAnchor(to, from, bounds)};
}

function drawPipes() {
  const container = buckets.getBoundingClientRect();
  if (!container.width || !container.height) return;
  pipeSvg.setAttribute('viewBox', `0 0 ${container.width} ${container.height}`);
  const bounds = sections.map((_, index) => bucketBounds(index, container));
  for (const [id, from, to] of [['gpu-ram', 0, 1], ['ram-ssd', 1, 2], ['gpu-ssd', 0, 2]]) {
    const route = pipeRoute(from, to, bounds);
    const group = document.getElementById(id);
    group.querySelector('path').setAttribute('d',
      `M ${route.start} ${route.firstY} H ${route.outside} V ${route.lastY} H ${route.end}`);
    const label = group.querySelector('.pipe-label');
    const x = route.outside + (route.side === 'left' ? -12 : 12);
    const y = (route.firstY + route.lastY) / 2;
    label.setAttribute('x', x);
    label.setAttribute('y', y);
    label.setAttribute('transform', `rotate(-90 ${x} ${y})`);
  }
}

function cellPoint(bucket, layer, expert, role, shape, container) {
  const canvas = canvases[bucket];
  const box = canvas.getBoundingClientRect();
  const scaleX = box.width / canvas.width;
  const scaleY = box.height / canvas.height;
  const cellX = layer % shape.perRow * shape.blockWidth + 4 +
    expert % shape.cols * 3 + role + .5;
  const cellY = Math.floor(layer / shape.perRow) * shape.blockHeight + 14 +
    Math.floor(expert / shape.cols) * 3 + 1.5;
  return {x: box.left - container.left + cellX * scaleX,
    y: box.top - container.top + cellY * scaleY};
}

function animateMovement(move, shape, epoch) {
  if (epoch !== animationEpoch || activeParticles.size >= 160) return;
  const container = buckets.getBoundingClientRect();
  if (!container.width || !container.height) return;
  const bounds = sections.map((_, index) => bucketBounds(index, container));
  const route = pipeRoute(move.before, move.after, bounds);
  const source = cellPoint(move.before, move.layer, move.expert, move.role, shape, container);
  const target = cellPoint(move.after, move.layer, move.expert, move.role, shape, container);
  const path = `M ${source.x} ${source.y} L ${route.start} ${source.y} ` +
    `V ${route.firstY} H ${route.outside} V ${route.lastY} ` +
    `H ${route.end} V ${target.y} H ${target.x}`;
  const pixel = document.createElementNS(svgNamespace, 'rect');
  pixel.setAttribute('x', '-2');
  pixel.setAttribute('y', '-2');
  pixel.setAttribute('width', '4');
  pixel.setAttribute('height', '4');
  pixel.classList.add('flow-pixel');
  const motion = document.createElementNS(svgNamespace, 'animateMotion');
  motion.setAttribute('path', path);
  motion.setAttribute('dur', '1.4s');
  motion.setAttribute('fill', 'freeze');
  pixel.append(motion);
  pipeSvg.append(pixel);
  activeParticles.add(pixel);
  const finish = () => {
    if (!activeParticles.delete(pixel)) return;
    motion.remove();
    pixel.setAttribute('x', String(target.x - 2));
    pixel.setAttribute('y', String(target.y - 2));
    pixel.classList.add('landed');
    setTimeout(() => pixel.remove(), 450);
  };
  motion.addEventListener('endEvent', finish, {once: true});
  setTimeout(finish, 2000);
  motion.beginElement();
}

async function lease(nextMode, model = alias.value) {
  if (!model) return;
  const response = await fetch('/api/expert-debug/mode', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({alias: model, viewer, mode: nextMode}), keepalive: true
  });
  const result = await response.json();
  if (!response.ok || result.status === 'unsupported')
    throw new Error(result.error || result.message || 'Debug capture unavailable');
  return result;
}

function layout(layers, experts) {
  const cols = Math.ceil(Math.sqrt(experts * 2));
  const rows = Math.ceil(experts / cols);
  const perRow = 6;
  const blockWidth = cols * 3 + 12;
  const blockHeight = rows * 3 + 18;
  return {cols, perRow, blockWidth, blockHeight,
    width: blockWidth * perRow, height: blockHeight * Math.ceil(layers / perRow)};
}

function tier(gpu, ram, bit) {
  return gpu & bit ? 0 : ram & bit ? 1 : 2;
}

function color(strength) {
  const value = Math.min(1, Math.max(0, strength));
  return [Math.round(37 + 199 * value), Math.round(99 - 48 * value), Math.round(214 - 171 * value)];
}

function drawStripe(image, width, x, y, rgb) {
  for (let dy = 0; dy < 3; dy++) {
    const index = ((y + dy) * width + x) * 4;
    image.data[index] = rgb[0];
    image.data[index + 1] = rgb[1];
    image.data[index + 2] = rgb[2];
    image.data[index + 3] = 255;
  }
}

function render(sample) {
  const total = sample.layers * sample.experts;
  if (![sample.gpu, sample.ram, sample.observations].every(value =>
      Array.isArray(value) && value.length === total)) throw new Error('Incomplete all-layer snapshot');
  if (!previous || previous.layers !== sample.layers || previous.experts !== sample.experts)
    heat = Array(total).fill(0);
  const elapsed = previous ? Math.max(.1, (sample.sampled_at_ms - previous.sampled_at_ms) / 1000) : .5;
  let hottest = 1;
  for (let index = 0; index < total; index++) {
    const delta = previous ? Math.max(0, sample.observations[index] - previous.observations[index]) : 0;
    heat[index] = heat[index] * .75 + delta / elapsed * .25;
    hottest = Math.max(hottest, heat[index]);
  }

  const shape = layout(sample.layers, sample.experts);
  const images = canvases.map(canvas => {
    if (canvas.width !== shape.width || canvas.height !== shape.height) {
      canvas.width = shape.width;
      canvas.height = shape.height;
    }
    const ctx = canvas.getContext('2d', {alpha: false});
    const pixels = ctx.createImageData(shape.width, shape.height);
    for (let index = 3; index < pixels.data.length; index += 4) pixels.data[index] = 255;
    return {ctx, pixels};
  });
  const counts = [0, 0, 0];
  const movement = {'gpu-ram': 0, 'gpu-ssd': 0, 'ram-ssd': 0};
  const movingPixels = [];
  let movesSeen = 0;
  for (let layer = 0; layer < sample.layers; layer++) {
    const blockX = layer % shape.perRow * shape.blockWidth;
    const blockY = Math.floor(layer / shape.perRow) * shape.blockHeight;
    for (let expert = 0; expert < sample.experts; expert++) {
      const index = layer * sample.experts + expert;
      const x = blockX + 4 + (expert % shape.cols) * 3;
      const y = blockY + 14 + Math.floor(expert / shape.cols) * 3;
      const rgb = color(Math.log1p(heat[index]) / Math.log1p(hottest));
      for (let role = 0; role < 3; role++) {
        const bit = 1 << role;
        const now = tier(sample.gpu[index], sample.ram[index], bit);
        drawStripe(images[now].pixels, shape.width, x + role, y, rgb);
        counts[now]++;
        if (previous && previous.gpu.length === total) {
          const before = tier(previous.gpu[index], previous.ram[index], bit);
          if (before !== now) {
            const pair = [names[before], names[now]].sort().join('-');
            movement[pair]++;
            movesSeen++;
            const move = {layer, expert, role, before, after: now};
            if (movingPixels.length < 48) movingPixels.push(move);
            else {
              const replace = Math.floor(Math.random() * movesSeen);
              if (replace < movingPixels.length) movingPixels[replace] = move;
            }
          }
        }
      }
    }
  }
  images.forEach(({ctx, pixels}) => {
    ctx.putImageData(pixels, 0, 0);
    ctx.fillStyle = '#9bb0bf';
    ctx.font = '10px system-ui';
    for (let layer = 0; layer < sample.layers; layer++) {
      const x = layer % shape.perRow * shape.blockWidth + 4;
      const y = Math.floor(layer / shape.perRow) * shape.blockHeight + 10;
      ctx.fillText(`Layer ${layer + 1}`, x, y);
    }
  });
  names.forEach((name, index) => {
    document.querySelector(`#${name}-count`).textContent =
      `${counts[index].toLocaleString()} / ${(total * 3).toLocaleString()} weight parts`;
  });
  for (const [pipe, count] of Object.entries(movement)) {
    const element = document.getElementById(pipe);
    element.querySelector('[data-count]').textContent = count.toLocaleString();
    element.dataset.moving = String(count > 0);
  }
  drawPipes();
  const epoch = animationEpoch;
  movingPixels.forEach((move, index) =>
    setTimeout(() => animateMovement(move, shape, epoch), index * 6));
  summary.replaceChildren();
  for (const [label, value] of [
    ['Experts', total.toLocaleString()], ['Sample cost', `${sample.capture_us} µs`],
    ['Dropped detail events', sample.dropped_events.toLocaleString()]]) {
    const item = document.createElement('span');
    item.textContent = `${label}: ${value}`;
    summary.append(item);
  }
  previous = sample;
  window.dispatchEvent(new CustomEvent('expert-snapshot', {detail: sample}));
}

async function poll() {
  if (!document.hidden && mode !== 'off' && currentAlias) {
    try {
      const params = new URLSearchParams({alias: currentAlias});
      const response = await fetch(`/api/expert-debug/snapshot?${params}`, {cache: 'no-store'});
      const sample = await response.json();
      if (!response.ok) throw new Error(sample.error || `HTTP ${response.status}`);
      status.textContent = sample.status === 'ok' ? 'Debug live' : sample.status;
      showPhase(sample.phase);
      if (sample.status === 'ok') {
        if (!previous || previous.sequence !== sample.sequence) render(sample);
        age.textContent = `Snapshot ${Math.max(0, (Date.now() - sample.sampled_at_ms) / 1000).toFixed(1)} s old`;
      }
    } catch (error) { status.textContent = error.message; }
  }
  setTimeout(poll, 500);
}

capture.addEventListener('change', async () => {
  const requested = capture.checked ? captureMode : 'off';
  try {
    await lease(requested);
    mode = requested;
    status.textContent = requested === 'off' ? 'Off' : 'Starting capture…';
    showPhase(requested === 'off' ? 'off' : 'idle');
    if (requested === 'off') {
      previous = null;
      clearAnimations();
      age.textContent = 'Capture off';
    }
  } catch (error) {
    capture.checked = false;
    mode = 'off';
    clearAnimations();
    showPhase('off');
    status.textContent = error.message;
  }
});
alias.addEventListener('change', async () => {
  const wasOn = mode !== 'off';
  if (wasOn && currentAlias) await lease('off', currentAlias).catch(() => {});
  currentAlias = alias.value;
  previous = null;
  clearAnimations();
  showPhase(wasOn ? 'idle' : 'off');
  if (wasOn) await lease(captureMode).catch(error => {
    capture.checked = false; mode = 'off'; status.textContent = error.message; showPhase('off');
  });
});
setInterval(() => {
  if (mode !== 'off' && !document.hidden)
    lease(mode, currentAlias).catch(error => { status.textContent = error.message; });
}, 10000);
window.addEventListener('pagehide', () => {
  if (mode !== 'off' && currentAlias)
    navigator.sendBeacon('/api/expert-debug/mode', new Blob([
      JSON.stringify({alias: currentAlias, viewer, mode: 'off'})], {type: 'application/json'}));
});

async function start() {
  try {
    const response = await fetch('/api/expert-monitor/targets', {cache: 'no-store'});
    const data = await response.json();
    for (const target of data.targets) alias.add(new Option(target.label, target.alias));
    if (data.targets.some(target => target.alias === 'treant')) alias.value = 'treant';
    currentAlias = alias.value;
    status.textContent = currentAlias ? 'Off' : 'No local models';
  } catch (error) { status.textContent = error.message; }
  poll();
  new ResizeObserver(drawPipes).observe(buckets);
  sections.forEach(section => new ResizeObserver(drawPipes).observe(section));
  drawPipes();
}
start();
