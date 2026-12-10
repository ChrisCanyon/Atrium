const model = document.getElementById('alias');
const enabled = document.getElementById('capture');
const canvas = document.getElementById('layer-map');
const scratchCanvas = document.getElementById('scratch-map');
const gpuWork = document.getElementById('gpu-work');
const cpuWork = document.getElementById('cpu-work');
const scratchWork = document.getElementById('scratch-work');
const scratchSource = document.getElementById('scratch-source');
const eventStatus = document.getElementById('event-status');
const passStatus = document.getElementById('pass-status');
const eventCount = document.getElementById('event-count');
const pauseButton = document.getElementById('pause');
const nextLayerButton = document.getElementById('next-layer');
const catchUpButton = document.getElementById('catch-up');
const speed = document.getElementById('speed');
const speedValue = document.getElementById('speed-value');

let snapshot = null;
let previous = null;
let heat = [];
let cursor = 0;
let queue = [];
let queueHead = 0;
let activeLayer = -1;
let activeExperts = new Set();
let gpuExperts = new Set();
let cpuExperts = new Set();
let scratch = new Map();
let priorLayer = -1;
let replayPhase = 'idle';
let passNumber = 0;
let paused = false;
let lastTick = performance.now();
let replayed = 0;
let clientDrops = 0;

function queuedCount() { return queue.length - queueHead; }

function takeEvent() {
  const event = queue[queueHead++];
  if (queueHead > 4096 && queueHead * 2 >= queue.length) {
    queue = queue.slice(queueHead);
    queueHead = 0;
  }
  return event;
}

function updateSpeedLabel() {
  const fast = Number(speed.value) > 180;
  speedValue.textContent = `${speed.value} events/s${fast ? ' · frames may skip layers' : ''}`;
}

function tier(gpu, ram) {
  if (gpu === 7) return '#4fc8e5';
  if (ram === 7) return '#e8b96c';
  if (gpu || ram) return '#ba84da';
  return '#788b9a';
}

function heatColor(value, top) {
  const strength = Math.log1p(value) / Math.log1p(Math.max(1, top));
  return `rgb(${Math.round(35 + 200 * strength)},${Math.round(91 - 42 * strength)},${Math.round(205 - 165 * strength)})`;
}

function draw() {
  if (!snapshot) return;
  const width = 80 + snapshot.experts * 4;
  const height = snapshot.layers * 13 + 15;
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext('2d', {alpha: false});
  context.fillStyle = '#080e14';
  context.fillRect(0, 0, width, height);
  const hottest = Math.max(1, ...heat);
  context.font = '10px system-ui';
  for (let layer = 0; layer < snapshot.layers; layer++) {
    const y = layer * 13 + 3;
    if (layer === activeLayer) {
      context.fillStyle = '#233b43';
      context.fillRect(0, y - 2, width, 12);
    }
    context.fillStyle = layer === activeLayer ? '#fff1b3' : '#8ea5b4';
    context.fillText(`L${layer + 1}`, 7, y + 8);
    for (let expert = 0; expert < snapshot.experts; expert++) {
      const index = layer * snapshot.experts + expert;
      const x = 70 + expert * 4;
      context.fillStyle = heatColor(heat[index] || 0, hottest);
      context.fillRect(x, y, 3, 7);
      context.strokeStyle = tier(snapshot.gpu[index], snapshot.ram[index]);
      context.lineWidth = 1;
      context.strokeRect(x + .5, y + .5, 2, 6);
      if (layer === activeLayer && activeExperts.has(expert)) {
        context.fillStyle = '#ffdb78';
        context.fillRect(x, y - 2, 3, 2);
      }
      if (layer === activeLayer && gpuExperts.has(expert)) {
        context.fillStyle = '#4fc8e5';
        context.fillRect(x, y + 8, 3, 2);
      }
      if (layer === activeLayer && cpuExperts.has(expert)) {
        context.fillStyle = '#ff9a52';
        context.fillRect(x, y + 8, 3, 2);
      }
    }
  }
  if (priorLayer >= 0 && activeLayer > priorLayer) {
    context.strokeStyle = '#f0c473';
    context.lineWidth = 2;
    context.beginPath();
    context.moveTo(59, priorLayer * 13 + 7);
    context.lineTo(59, activeLayer * 13 + 7);
    context.stroke();
    context.fillStyle = '#f0c473';
    context.fillText('↓', 53, activeLayer * 13 + 10);
  }
  drawScratch();
}

function drawScratch() {
  if (!snapshot) return;
  scratchCanvas.width = 70 + snapshot.experts * 4;
  scratchCanvas.height = 24;
  const context = scratchCanvas.getContext('2d', {alpha: false});
  context.fillStyle = '#080e14';
  context.fillRect(0, 0, scratchCanvas.width, 24);
  context.fillStyle = '#a9bdc9';
  context.font = '10px system-ui';
  context.fillText(activeLayer < 0 ? '—' : `L${activeLayer + 1}`, 7, 15);
  let ram = 0;
  let disk = 0;
  for (const [expert, parts] of scratch) {
    for (let role = 0; role < 3; role++) {
      if (!(parts.mask & (1 << role))) continue;
      const fromRam = Boolean(parts.ramMask & (1 << role));
      context.fillStyle = fromRam ? '#e8b96c' : '#4d91ee';
      context.fillRect(70 + expert * 4, 4 + role * 6, 3, 5);
      if (fromRam) ram++; else disk++;
    }
  }
  scratchSource.textContent = scratch.size ? `${scratch.size} experts · ${ram} RAM parts · ${disk} SSD parts` : 'No active scratch copy';
}

function resetActivity() {
  gpuExperts.clear(); cpuExperts.clear(); scratch.clear(); activeExperts.clear();
  gpuWork.textContent = 'GPU graph idle';
  cpuWork.textContent = 'CPU idle';
  scratchWork.textContent = 'GPU scratch empty';
}

function markEventGap() {
  activeLayer = -1;
  priorLayer = -1;
  passNumber = 0;
  replayPhase = 'unknown';
  resetActivity();
  passStatus.textContent = 'Event gap · pass and phase unknown until the next phase marker';
}

window.addEventListener('expert-snapshot', ({detail}) => {
  const total = detail.layers * detail.experts;
  if (!previous || previous.layers !== detail.layers || previous.experts !== detail.experts)
    heat = Array(total).fill(0);
  const elapsed = previous ? Math.max(.1, (detail.sampled_at_ms - previous.sampled_at_ms) / 1000) : .5;
  for (let index = 0; index < total; index++) {
    const delta = previous ? Math.max(0, detail.observations[index] - previous.observations[index]) : 0;
    heat[index] = heat[index] * .75 + delta / elapsed * .25;
  }
  previous = detail;
  snapshot = detail;
  draw();
});

function replay(event) {
  if (event.kind === 'phase') {
    replayPhase = ['idle', 'prefill', 'decode'][event.count] || 'idle';
    priorLayer = -1;
    activeLayer = -1;
    passNumber = 0;
    resetActivity();
    passStatus.textContent = replayPhase === 'idle' ? 'Request idle' : `Starting ${replayPhase}`;
  } else if (event.kind === 'batch_layer' || event.kind === 'decode_layer') {
    const newPass = activeLayer < 0 || event.layer <= activeLayer;
    priorLayer = newPass ? -1 : activeLayer;
    if (newPass) passNumber++;
    activeLayer = event.layer;
    resetActivity();
    const passKind = replayPhase === 'prefill' ? 'Prompt batch' :
      replayPhase === 'decode' ?
        (event.kind === 'batch_layer' ? 'Speculative verification' : 'Token decode') :
        (event.kind === 'batch_layer' ? 'Model batch' : 'Model token');
    if (newPass) passStatus.textContent = `Pass ${passNumber}: ${passKind} · ${event.count} token${event.count === 1 ? '' : 's'} · restarted at layer ${event.layer + 1}`;
    eventStatus.textContent = `${passKind} · layer ${event.layer + 1} · ${event.count} token${event.count === 1 ? '' : 's'}`;
  } else if (event.kind === 'selection') {
    activeLayer = event.layer;
    activeExperts = new Set();
    for (let index = 0; index < event.values.length; index += 2)
      activeExperts.add(event.values[index]);
    eventStatus.textContent = `Layer ${event.layer + 1} · ${event.count} routed selections`;
  } else if (event.kind === 'placement') {
    eventStatus.textContent = `${event.count} weight parts changed tier in a sampled interval`;
  } else if (event.kind === 'scratch') {
    if (activeLayer !== event.layer) resetActivity();
    activeLayer = event.layer;
    scratch.clear();
    for (let index = 0; index < event.values.length; index += 3)
      scratch.set(event.values[index], {mask: event.values[index + 1], ramMask: event.values[index + 2]});
    scratchWork.textContent = `${scratch.size} experts in temporary GPU slots`;
  } else if (event.kind === 'gpu_begin' || event.kind === 'cpu_begin') {
    activeLayer = event.layer;
    const target = event.kind === 'gpu_begin' ? gpuExperts : cpuExperts;
    target.clear();
    for (const expert of event.values) target.add(expert);
    if (event.kind === 'gpu_begin') gpuWork.textContent = `${target.size} GPU experts · graph in flight`;
    else cpuWork.textContent = `${target.size} CPU experts executing`;
  } else if (event.kind === 'gpu_end' || event.kind === 'cpu_end') {
    if (event.kind === 'gpu_end') {
      gpuExperts.clear(); scratch.clear();
      gpuWork.textContent = 'GPU graph idle';
      scratchWork.textContent = 'GPU scratch empty';
    } else {
      cpuExperts.clear();
      cpuWork.textContent = 'CPU idle';
    }
  }
  replayed++;
  eventCount.textContent = `${replayed.toLocaleString()} replayed · ${queuedCount().toLocaleString()} queued · ${clientDrops.toLocaleString()} skipped in browser`;
}

async function pollEvents() {
  if (enabled.checked && model.value && !document.hidden) {
    try {
      const query = new URLSearchParams({alias: model.value, since: String(cursor)});
      const response = await fetch(`/api/expert-debug/events?${query}`, {cache: 'no-store'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
      for (const event of result.events || []) {
        if (event.sequence !== cursor + 1 && (cursor || event.sequence > 1)) {
          clientDrops += Math.max(0, event.sequence - cursor - 1);
          markEventGap();
        }
        queue.push(event);
        cursor = event.sequence;
      }
      if (queuedCount() > 100000) {
        const skipped = queuedCount() - 100000;
        clientDrops += skipped;
        queueHead += skipped;
        markEventGap();
      }
      if (result.dropped_events)
        eventCount.textContent = `${result.dropped_events.toLocaleString()} events dropped by runtime`;
    } catch (error) { eventStatus.textContent = error.message; }
  }
  setTimeout(pollEvents, 30);
}

function play(now) {
  if (!paused && queuedCount()) {
    const interval = 1000 / Number(speed.value);
    let steps = 0;
    while (queuedCount() && now - lastTick >= interval && steps < 512) {
      replay(takeEvent());
      lastTick += interval;
      steps++;
    }
    if (steps) draw();
  } else {
    lastTick = now;
  }
  requestAnimationFrame(play);
}

pauseButton.addEventListener('click', () => {
  paused = !paused;
  pauseButton.textContent = paused ? 'Resume replay' : 'Pause replay';
});
nextLayerButton.addEventListener('click', () => {
  paused = true;
  pauseButton.textContent = 'Resume replay';
  let reachedLayer = false;
  let steps = 0;
  while (queuedCount() && steps < 4096) {
    const next = queue[queueHead];
    if (reachedLayer && (next.kind === 'batch_layer' || next.kind === 'decode_layer')) break;
    const event = takeEvent();
    replay(event);
    if (event.kind === 'batch_layer' || event.kind === 'decode_layer') reachedLayer = true;
    steps++;
  }
  lastTick = performance.now();
  draw();
});
catchUpButton.addEventListener('click', () => {
  speed.value = '8000';
  updateSpeedLabel();
  paused = false;
  pauseButton.textContent = 'Pause replay';
});
speed.addEventListener('input', updateSpeedLabel);
model.addEventListener('change', () => {
  cursor = 0; queue = []; queueHead = 0; previous = null; snapshot = null;
  activeLayer = -1; priorLayer = -1; activeExperts.clear();
  replayPhase = 'idle'; passNumber = 0; passStatus.textContent = 'Waiting for a model pass';
  resetActivity();
});
enabled.addEventListener('change', () => {
  if (!enabled.checked) { queue = []; queueHead = 0; cursor = 0; resetActivity(); draw(); eventStatus.textContent = 'Capture off'; passStatus.textContent = 'Capture off'; }
});
updateSpeedLabel();
pollEvents();
requestAnimationFrame(play);
