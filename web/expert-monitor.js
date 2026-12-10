const aliasSelect = document.querySelector('#alias');
const layerSelect = document.querySelector('#layer');
const status = document.querySelector('#status');
const sampleAge = document.querySelector('#sample-age');
const summary = document.querySelector('#summary');
const grid = document.querySelector('#expert-grid');
const gridNote = document.querySelector('#grid-note');
const detail = document.querySelector('#detail');
const moves = document.querySelector('#moves');

const roles = ['Gate', 'Up', 'Down'];
let previous = null;
let activity = [];
let selectedExpert = null;
let cells = [];
let sample = null;

function resetView() {
  previous = null;
  sample = null;
  activity = [];
  selectedExpert = null;
  cells = [];
  grid.replaceChildren();
  moves.replaceChildren();
  summary.replaceChildren();
  detail.textContent = 'Select a square to see its placement.';
  gridNote.textContent = '';
}

function tier(gpuMask, ramMask, bit) {
  if (gpuMask & bit) return 'GPU';
  if (ramMask & bit) return 'RAM';
  return 'SSD';
}

function wholeTier(gpuMask, ramMask) {
  const locations = roles.map((_, role) => tier(gpuMask, ramMask, 1 << role));
  return locations.every(location => location === locations[0]) ? locations[0].toLowerCase() : 'mixed';
}

function addMetric(label, value) {
  const box = document.createElement('div');
  box.className = 'metric';
  const number = document.createElement('strong');
  number.textContent = value;
  const caption = document.createElement('span');
  caption.textContent = label;
  box.append(number, caption);
  summary.append(box);
}

function showExpert(id) {
  selectedExpert = id;
  cells.forEach((cell, index) => { cell.dataset.selected = String(index === id); });
  if (!sample) return;
  detail.replaceChildren();
  const name = document.createElement('strong');
  name.textContent = `Expert ${id} · layer ${sample.layer}`;
  detail.append(name);
  for (let role = 0; role < roles.length; role++) {
    const row = document.createElement('div');
    row.className = 'role';
    const label = document.createElement('span');
    label.textContent = roles[role];
    const location = document.createElement('span');
    location.textContent = tier(sample.gpu_mask[id], sample.ram_mask[id], 1 << role);
    row.append(label, location);
    detail.append(row);
  }
  if (sample.observations_available) {
    const observed = document.createElement('p');
    observed.textContent = `${sample.observations[id].toLocaleString()} activations observed since load. The color uses the recent rate in this browser.`;
    detail.append(observed);
  }
}

function ensureCells(count) {
  if (cells.length === count) return;
  grid.replaceChildren();
  cells = Array.from({length: count}, (_, id) => {
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'expert';
    cell.textContent = id;
    cell.setAttribute('aria-label', `Expert ${id}`);
    cell.addEventListener('click', () => showExpert(id));
    grid.append(cell);
    return cell;
  });
}

function reportMoves(current, old) {
  if (!old || old.layer !== current.layer || old.experts !== current.experts) return 0;
  let changed = 0;
  for (let id = 0; id < current.experts; id++) {
    const changes = [];
    for (let role = 0; role < roles.length; role++) {
      const bit = 1 << role;
      const before = tier(old.gpu_mask[id], old.ram_mask[id], bit);
      const after = tier(current.gpu_mask[id], current.ram_mask[id], bit);
      if (before !== after) changes.push(`${roles[role]} ${before} → ${after}`);
    }
    if (!changes.length) continue;
    changed++;
    cells[id].classList.remove('moved');
    void cells[id].offsetWidth;
    cells[id].classList.add('moved');
    const item = document.createElement('li');
    const when = document.createElement('time');
    when.textContent = new Date(current.sampled_at_unix_ms).toLocaleTimeString();
    item.append(when, document.createTextNode(` #${id}: ${changes.join(', ')}`));
    moves.prepend(item);
  }
  while (moves.children.length > 100) moves.lastElementChild.remove();
  return changed;
}

function updateActivity(current, old) {
  if (activity.length !== current.experts || !old || old.layer !== current.layer) {
    activity = Array(current.experts).fill(0);
    return;
  }
  const elapsed = Math.max(0.5, (current.sampled_at_unix_ms - old.sampled_at_unix_ms) / 1000);
  for (let id = 0; id < current.experts; id++) {
    const delta = Math.max(0, current.observations[id] - old.observations[id]);
    activity[id] = activity[id] * 0.72 + (delta / elapsed) * 0.28;
  }
}

function render(current) {
  if (!Array.isArray(current.gpu_mask) || current.gpu_mask.length !== current.experts ||
      !Array.isArray(current.ram_mask) || current.ram_mask.length !== current.experts ||
      !Array.isArray(current.observations) || current.observations.length !== current.experts) {
    throw new Error('Invalid expert snapshot');
  }
  ensureCells(current.experts);
  updateActivity(current, previous);
  const moved = reportMoves(current, previous);
  const counts = {gpu: 0, ram: 0, ssd: 0, mixed: 0};
  const hottest = Math.max(1, ...activity);
  for (let id = 0; id < current.experts; id++) {
    const placement = wholeTier(current.gpu_mask[id], current.ram_mask[id]);
    counts[placement]++;
    const cell = cells[id];
    cell.dataset.tier = placement;
    const strength = current.observations_available
      ? Math.log1p(activity[id]) / Math.log1p(hottest) : 0;
    cell.style.setProperty('--heat', (strength * 0.78).toFixed(2));
    cell.title = `Expert ${id}: ${roles.map((role, index) => `${role} ${tier(current.gpu_mask[id], current.ram_mask[id], 1 << index)}`).join(', ')}; ${current.observations[id]} activations since load`;
  }
  summary.replaceChildren();
  addMetric('GPU experts', counts.gpu);
  addMetric('RAM experts', counts.ram);
  addMetric('SSD experts', counts.ssd);
  addMetric('Mixed roles', counts.mixed);
  addMetric('Moved this sample', moved);
  addMetric('RAM expert cache', `${(current.ram_resident_bytes / 2**30).toFixed(1)} / ${(current.ram_capacity_bytes / 2**30).toFixed(1)} GiB`);
  if (Number.isFinite(current.capture_microseconds))
    addMetric('Snapshot cost', `${current.capture_microseconds} µs`);
  gridNote.textContent = current.observations_available
    ? `${current.experts} IDs · recent heat` : `${current.experts} IDs · activation tracing off`;
  previous = current;
  sample = current;
  if (selectedExpert !== null && selectedExpert < current.experts) showExpert(selectedExpert);
}

function updateLayers(count) {
  if (layerSelect.options.length === count) return;
  const chosen = Number(layerSelect.value) || 0;
  layerSelect.replaceChildren();
  for (let layer = 0; layer < count; layer++) {
    const option = new Option(String(layer), String(layer));
    layerSelect.add(option);
  }
  layerSelect.value = String(Math.min(chosen, count - 1));
}

async function poll() {
  if (!document.hidden && aliasSelect.value) {
    try {
      const params = new URLSearchParams({alias: aliasSelect.value, layer: layerSelect.value || '0'});
      const response = await fetch(`/api/expert-monitor/snapshot?${params}`, {cache: 'no-store'});
      if (!response.ok) throw new Error(`Monitor HTTP ${response.status}`);
      const current = await response.json();
      if (current.layers > 0) updateLayers(current.layers);
      status.textContent = current.status === 'ok' ? 'Live' : (current.message || current.status);
      if (current.status === 'ok' && current.layer === Number(layerSelect.value)) {
        if (!previous || current.sequence !== previous.sequence) render(current);
        const age = Math.max(0, (Date.now() - current.sampled_at_unix_ms) / 1000);
        sampleAge.textContent = `Snapshot ${age.toFixed(1)} s old`;
      } else {
        sampleAge.textContent = current.status === 'warming' ? 'Sampling selected layer…' : 'No live sample';
      }
    } catch (error) {
      status.textContent = error.message;
    }
  }
  setTimeout(poll, document.hidden ? 1000 : 500);
}

aliasSelect.addEventListener('change', resetView);
layerSelect.addEventListener('change', resetView);

async function start() {
  try {
    const response = await fetch('/api/expert-monitor/targets', {cache: 'no-store'});
    if (!response.ok) throw new Error(`Monitor HTTP ${response.status}`);
    const {targets} = await response.json();
    for (const target of targets) aliasSelect.add(new Option(target.label, target.alias));
    if (targets.some(target => target.alias === 'treant')) aliasSelect.value = 'treant';
    updateLayers(1);
    status.textContent = targets.length ? 'Waiting for model' : 'No local models';
  } catch (error) {
    status.textContent = error.message;
  }
  poll();
}

start();
