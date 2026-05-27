const log = document.getElementById('log');
const viewer = document.getElementById('viewer');
const splitter = document.getElementById('splitter');
const devicePane = document.getElementById('devicePane');
let screen = document.getElementById('screen');
const connectionBanner = document.getElementById('connectionBanner');
const connectingState = document.getElementById('connectingState');
const connectingText = document.getElementById('connectingText');
const buttonTooltip = document.getElementById('buttonTooltip');
const layout = document.getElementById('layout');
const toggleDevice = document.getElementById('toggleDevice');
const toggleLog = document.getElementById('toggleLog');
const screenshot = document.getElementById('screenshot');
const filter = document.getElementById('filter');
const level = document.getElementById('level');
const maxLines = document.getElementById('maxLines');
const auto = document.getElementById('auto');
const wrap = document.getElementById('wrap');
const theme = document.getElementById('theme');
const deviceOptions = document.getElementById('deviceOptions');
const deviceOptionsMenu = document.getElementById('deviceOptionsMenu');
const deviceToolbar = document.querySelector('.device-toolbar');
const logOptions = document.getElementById('logOptions');
const logOptionsMenu = document.getElementById('logOptionsMenu');
const logToolbar = document.querySelector('.toolbar');
const columnMenu = document.getElementById('columnMenu');
const clear = document.getElementById('clear');
const dump = document.getElementById('dump');
const status = document.getElementById('status');
const levelRank = {V: 0, D: 1, I: 2, W: 3, E: 4, F: 4, A: 5};
let rows = [];
let rendered = [];
let autoScroll = true;
let pending = [];
let scheduled = false;
let dropped = 0;
let programmaticScroll = false;
let filterScheduled = false;
let filterRun = 0;
let connectionLost = false;
let viewerReady = false;
let screenReady = false;
let imageRefreshTimer = null;
let preloadVideo = null;
let screenPixelWidth = 0;
let screenPixelHeight = 0;
let overflowRefreshScheduled = false;
const overflowGroups = [];
const logFilterMinWidth = 360;
const screenConfig = {
  width: Number('__SCREEN_WIDTH__') || 720,
  height: Number('__SCREEN_HEIGHT__') || 1280,
  backend: __SCREEN_BACKEND__,
  scrcpyAvailable: __SCRCPY_AVAILABLE__,
};
const viewerDefaults = {
  theme: __VIEWER_THEME__,
  logcatOpen: __LOGCAT_OPEN__,
  viewstreamOpen: __VIEWSTREAM_OPEN__,
};
const deviceFetch = createDeviceRequestQueue();
const keyboardForwarding = initKeyboardForwarding(devicePane);
const touchForwarding = createTouchForwarding(deviceFetch);
let h264Stream;
let screenGesture = null;
const screenTapSlopPx = 12;
const screenLongPressMs = 500;
const screenMoveThrottleMs = 32;
const screenSystemGestureBottomEdgeRatio = 0.08;
const screenSystemGestureMinDistanceRatio = 0.12;
const screenSystemGestureOverviewMs = 900;
const layoutStackIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v6H4z"></path><path d="M4 15h16v4H4z"></path></svg>';
const layoutSideIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h6v16H5z"></path><path d="M15 4h4v16h-4z"></path></svg>';
const logColumns = [
  ['time', '190px'],
  ['process', '96px'],
  ['tag', 'minmax(120px, 210px)'],
  ['package', 'minmax(120px, 240px)'],
  ['level', '24px'],
];
const messageColumn = 'minmax(240px, 1fr)';

matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
  if (!savedTheme()) setTheme(osTheme());
});

function lineLevel(text) {
  const match = text.match(/^\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+\s+\d+\s+\d+\s+([VDIWEAF])\s+/);
  return match ? match[1] : 'I';
}

function matches(row) {
  const min = level.value;
  if (min && (levelRank[row.level] ?? 2) < levelRank[min]) return false;
  const q = filter.value.trim();
  if (!q) return true;
  const text = row.searchText || searchableText(row);
  try {
    return new RegExp(q, 'i').test(text);
  } catch {
    return text.includes(q.toLowerCase());
  }
}

function renderRow(row) {
  const el = document.createElement('div');
  el.className = 'row ' + row.level;
  el.dataset.level = row.level;
  el.dataset.text = row.text.toLowerCase();
  const parsed = parseLogcat(row);
  el.innerHTML = '<span class="time"></span><span class="process"></span><span class="tag"></span><span class="package"></span><span class="priority"></span><span class="message"></span>';
  el.children[0].textContent = parsed.time;
  el.children[1].textContent = parsed.process;
  el.children[2].textContent = parsed.tag;
  el.children[2].title = parsed.tag;
  el.children[3].textContent = parsed.package;
  el.children[3].title = parsed.package;
  el.children[4].textContent = parsed.level;
  el.children[5].textContent = parsed.message;
  return el;
}

function parseLogcat(row) {
  if (row.time) {
    return {
      time: row.time,
      process: row.pid && row.tid ? row.pid + '-' + row.tid : '',
      tag: row.tag || '',
      package: row.package || '',
      level: row.level,
      message: row.message || row.text,
    };
  }
  const match = row.text.match(/^(\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+)\s+(\d+)\s+(\d+)\s+([VDIWEAF])\s+([^:]+):\s?(.*)$/);
  if (!match) return {time: '', process: '', tag: '', package: '', level: row.level, message: row.text};
  return {time: match[1], process: match[2] + '-' + match[3], tag: match[5], package: '', level: match[4], message: match[6]};
}

function applyFilters() {
  const run = ++filterRun;
  const wasAtEnd = isAtEnd();
  log.textContent = '';
  rendered = [];
  updateStatus();
  const max = maxLineLimit();
  let index = 0;
  let shown = 0;
  function chunk() {
    if (run !== filterRun) return;
    const frag = document.createDocumentFragment();
    const start = performance.now();
    while (index < rows.length && performance.now() - start < 8) {
      const row = rows[index++];
      if (!matches(row)) continue;
      if (max !== null && shown >= max) {
        dropped++;
        continue;
      }
      const el = renderRow(row);
      rendered.push(el);
      frag.appendChild(el);
      shown++;
    }
    log.appendChild(frag);
    updateStatus();
    if (index < rows.length) {
      requestAnimationFrame(chunk);
      return;
    }
    trimRendered();
    updateStatus();
    if (autoScroll && wasAtEnd) scrollToEnd();
  }
  requestAnimationFrame(chunk);
}

function maxLineLimit() {
  const value = maxLines.value.trim();
  if (!value) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function dumpLimitQuery() {
  const limit = maxLineLimit();
  return limit === null ? '' : '?limit=' + encodeURIComponent(limit);
}

function trimRendered() {
  const max = maxLineLimit();
  if (max === null) return;
  while (rendered.length > max) {
    rendered.shift().remove();
    dropped++;
  }
}

function updateStatus() {
  status.textContent = rendered.length + '/' + rows.length;
  updateStatusSpace();
}

function updateStatusSpace() {
  const width = Math.ceil(status.getBoundingClientRect().width);
  status.parentElement.style.setProperty('--status-space', Math.max(40, width + 18) + 'px');
}

function scrollToEnd() {
  programmaticScroll = true;
  log.scrollTop = log.scrollHeight;
  requestAnimationFrame(() => { programmaticScroll = false; });
}

function isAtEnd() {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 40;
}

function enqueue(row) {
  row.searchText = searchableText(row);
  rows.push(row);
  trimRows();
  pending.push(row);
  if (!scheduled) {
    scheduled = true;
    requestAnimationFrame(flush);
  }
}

function trimRows() {
  const max = maxLineLimit();
  if (max === null) return;
  while (rows.length > max) rows.shift();
}

function flush() {
  scheduled = false;
  const wasAtEnd = isAtEnd();
  const frag = document.createDocumentFragment();
  for (const row of pending) {
    if (!matches(row)) continue;
    const el = renderRow(row);
    rendered.push(el);
    frag.appendChild(el);
  }
  pending = [];
  log.appendChild(frag);
  trimRendered();
  updateStatus();
  if (autoScroll && wasAtEnd) scrollToEnd();
}

function searchableText(row) {
  return [
    row.text,
    row.time,
    row.pid,
    row.tid,
    row.tag,
    row.package,
    row.message,
  ].filter(Boolean).join(' ').toLowerCase();
}

function scheduleFilter() {
  if (filterScheduled) return;
  filterScheduled = true;
  requestAnimationFrame(() => {
    filterScheduled = false;
    applyFilters();
  });
}

function setConnectionLost(lost) {
  connectionLost = lost;
  connectionBanner.classList.toggle('visible', lost);
  if (lost && !screenReady && !isScreenErrorVisible()) setScreenError('Viewer connection lost');
}

function setViewerReady() {
  viewerReady = true;
}

function setScreenLoading(text = 'Loading emulator screen', reset = false) {
  if (reset) screenReady = false;
  if (!screenReady) setScreenStatus('loading', text);
}

function setScreenError(text = 'Emulator screen unavailable', reset = false) {
  if (reset) screenReady = false;
  if (!screenReady) setScreenStatus('error', text);
}

function setScreenStatus(kind, text) {
  connectingText.textContent = text;
  connectingState.classList.remove('hidden');
  connectingState.classList.toggle('error', kind === 'error');
  devicePane.classList.add('screen-empty');
}

function hideScreenStatus() {
  connectingState.classList.add('hidden');
  connectingState.classList.remove('error');
  devicePane.classList.remove('screen-empty');
}

function isScreenErrorVisible() {
  return !screenReady && connectingState.classList.contains('error');
}

auto.onclick = () => {
  autoScroll = true;
  auto.classList.add('active');
  scrollToEnd();
};
wrap.onclick = () => {
  const wasAtEnd = isAtEnd();
  const wrapped = log.classList.toggle('nowrap') === false;
  wrap.classList.toggle('active', wrapped);
  if (autoScroll && wasAtEnd) scrollToEnd();
};
theme.onclick = () => {
  setTheme(document.documentElement.classList.contains('light') ? 'dark' : 'light', true);
};
logOptions.onclick = () => {
  setLogOptionsOpen(!logOptionsMenu.classList.contains('open'));
};
deviceOptions.onclick = () => {
  setDeviceOptionsOpen(!deviceOptionsMenu.classList.contains('open'));
};
clear.onclick = () => {
  rows = [];
  rendered = [];
  pending = [];
  dropped = 0;
  log.textContent = '';
  updateStatus();
};
dump.onclick = async () => {
  await download('/dump' + dumpLimitQuery());
};

screenshot.onclick = async () => {
  await downloadSafely('/screenshot.png');
};

for (const button of document.querySelectorAll('button[data-key]')) {
  button.addEventListener('click', () => {
    sendKeyEvent(button.dataset.key);
    focusDevicePane();
  });
}

for (const button of document.querySelectorAll('button[data-rotate]')) {
  button.addEventListener('click', () => {
    deviceFetch('/rotate?direction=' + encodeURIComponent(button.dataset.rotate), focusDevicePane);
  });
}

layout.onclick = () => {
  applyLayout(viewer.classList.contains('top') ? 'side' : 'top');
  saveViewerPrefs();
  queueResponsiveOverflow();
};
toggleDevice.onclick = () => {
  setDeviceVisible(viewer.classList.contains('hide-device'));
  saveViewerPrefs();
  queueResponsiveOverflow();
};
toggleLog.onclick = () => {
  setLogVisible(viewer.classList.contains('hide-log'));
  saveViewerPrefs();
  queueResponsiveOverflow();
};

async function download(url) {
  const anchor = document.createElement('a');
  anchor.href = url;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

async function downloadSafely(url) {
  const response = await fetch(url, {cache: 'no-store'});
  if (!response.ok) return;
  const blob = await response.blob();
  const anchor = document.createElement('a');
  anchor.href = URL.createObjectURL(blob);
  anchor.download = downloadFilename(response) || '';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(anchor.href), 1000);
}

function downloadFilename(response) {
  const disposition = response.headers.get('content-disposition') || '';
  const match = disposition.match(/filename="?([^"]+)"?/i);
  return match ? match[1] : '';
}

function setTheme(value, persist = false) {
  const light = value === 'light';
  document.documentElement.classList.toggle('light', light);
  theme.classList.toggle('active', light);
  theme.setAttribute('aria-pressed', String(light));
  if (persist) localStorage.setItem('androidViewerLogcatTheme', light ? 'light' : 'dark');
}
function savedTheme() {
  const value = localStorage.getItem('androidViewerLogcatTheme');
  return value === 'light' || value === 'dark' ? value : null;
}
function defaultTheme() {
  if (viewerDefaults.theme === 'light' || viewerDefaults.theme === 'dark') return viewerDefaults.theme;
  return osTheme();
}
function osTheme() {
  return matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

function loadColumnPrefs() {
  const prefs = JSON.parse(localStorage.getItem('androidViewerLogcatColumns') || '{}');
  for (const input of columnMenu.querySelectorAll('input[data-column]')) {
    if (prefs[input.dataset.column] === false) input.checked = false;
    applyColumn(input.dataset.column, input.checked);
  }
}

function saveColumnPrefs() {
  const prefs = {};
  for (const input of columnMenu.querySelectorAll('input[data-column]')) {
    prefs[input.dataset.column] = input.checked;
  }
  localStorage.setItem('androidViewerLogcatColumns', JSON.stringify(prefs));
}

function applyColumn(column, visible) {
  document.documentElement.classList.toggle('hide-' + column, !visible);
  syncLogColumnGrid();
}

function syncLogColumnGrid() {
  const visibleColumns = logColumns
    .filter(([column]) => !document.documentElement.classList.contains('hide-' + column))
    .map(([, width]) => width);
  document.documentElement.style.setProperty('--log-grid-columns', [...visibleColumns, messageColumn].join(' '));
}

function setLogOptionsOpen(open) {
  if (open) setDeviceOptionsOpen(false);
  setOptionsOpen(logOptions, logOptionsMenu, open);
}

function positionLogOptionsMenu() {
  positionOptionsMenu(logOptions, logOptionsMenu);
}

function setDeviceOptionsOpen(open) {
  if (open) setLogOptionsOpen(false);
  setOptionsOpen(deviceOptions, deviceOptionsMenu, open);
}

function positionDeviceOptionsMenu() {
  positionOptionsMenu(deviceOptions, deviceOptionsMenu);
}

function setOptionsOpen(button, menu, open) {
  if (open && button.parentElement.hidden) return;
  menu.classList.toggle('open', open);
  button.setAttribute('aria-expanded', String(open));
  if (open) positionOptionsMenu(button, menu);
}

function positionOptionsMenu(button, menu) {
  const gap = 6;
  const buttonRect = button.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  let left = buttonRect.right - menuRect.width;
  let top = buttonRect.bottom + gap;
  left = Math.max(gap, Math.min(window.innerWidth - menuRect.width - gap, left));
  if (top + menuRect.height > window.innerHeight - gap) {
    top = buttonRect.top - menuRect.height - gap;
  }
  top = Math.max(gap, top);
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
}

function initResponsiveOverflow() {
  setupOverflowGroup('device', deviceToolbar, deviceOptions.parentElement, deviceOptionsMenu, deviceOptions);
  setupOverflowGroup('log', logToolbar, logOptions.parentElement, logOptionsMenu, logOptions);
  if ('ResizeObserver' in window) {
    const observer = new ResizeObserver(queueResponsiveOverflow);
    observer.observe(deviceToolbar);
    observer.observe(logToolbar);
    observer.observe(viewer);
  }
  queueResponsiveOverflow();
}

function setupOverflowGroup(name, toolbar, wrap, menu, button) {
  const actions = Array.from(toolbar.querySelectorAll('[data-overflow-group="' + name + '"]'));
  actions.forEach((action, index) => {
    action.dataset.overflowIndex = String(index);
  });
  overflowGroups.push({name, toolbar, wrap, menu, button, actions});
}

function queueResponsiveOverflow() {
  if (overflowRefreshScheduled) return;
  overflowRefreshScheduled = true;
  requestAnimationFrame(() => {
    overflowRefreshScheduled = false;
    refreshResponsiveOverflow();
  });
}

function refreshResponsiveOverflow() {
  for (const group of overflowGroups) refreshOverflowGroup(group);
}

function refreshOverflowGroup(group) {
  const menuWasOpen = group.menu.classList.contains('open');
  const hidden = new Set();
  renderOverflowGroup(group, hidden);
  group.wrap.hidden = !hasMenuExtras(group);
  if (!overflowNeeded(group)) {
    syncOverflowMenu(group, menuWasOpen);
    return;
  }

  group.wrap.hidden = false;
  const candidates = [...group.actions].sort((a, b) => overflowPriority(b) - overflowPriority(a) || overflowIndex(b) - overflowIndex(a));
  for (const action of candidates) {
    hidden.add(action);
    renderOverflowGroup(group, hidden);
    if (!overflowNeeded(group)) break;
  }
  syncOverflowMenu(group, menuWasOpen);
}

function renderOverflowGroup(group, hidden) {
  const anchor = group.menu.querySelector('[data-menu-extra]');
  for (const action of group.actions) {
    action.classList.toggle('in-menu', hidden.has(action));
    if (hidden.has(action)) {
      group.menu.insertBefore(action, anchor);
    } else {
      group.toolbar.insertBefore(action, group.wrap);
    }
  }
}

function syncOverflowMenu(group, menuWasOpen) {
  const hasOverflowActions = group.actions.some((action) => action.classList.contains('in-menu'));
  const hasItems = hasOverflowActions || hasMenuExtras(group);
  group.wrap.hidden = !hasItems;
  group.button.disabled = !hasItems;
  if (!hasItems) {
    setOptionsOpen(group.button, group.menu, false);
  } else if (menuWasOpen) {
    positionOptionsMenu(group.button, group.menu);
  }
}

function toolbarOverflows(group) {
  return group.toolbar.scrollWidth > group.toolbar.clientWidth + 1;
}

function overflowNeeded(group) {
  return toolbarOverflows(group) || primaryControlsTooTight(group);
}

function primaryControlsTooTight(group) {
  if (group.name !== 'log') return false;
  const visibleActions = group.actions.some((action) => !action.classList.contains('in-menu'));
  return visibleActions && filter.parentElement.getBoundingClientRect().width < logFilterMinWidth;
}

function hasMenuExtras(group) {
  return Boolean(group.menu.querySelector('[data-menu-extra]'));
}

function overflowPriority(action) {
  return Number(action.dataset.overflowPriority || 0);
}

function overflowIndex(action) {
  return Number(action.dataset.overflowIndex || 0);
}

function loadViewerPrefs() {
  const prefs = JSON.parse(localStorage.getItem('androidViewerPrefs') || '{}');
  applyLayout(prefs.layout || (matchMedia('(max-width: 900px)').matches ? 'top' : 'side'));
  if (prefValue(prefs, 'hideDevice', !viewerDefaults.viewstreamOpen)) viewer.classList.add('hide-device');
  if (prefValue(prefs, 'hideLog', !viewerDefaults.logcatOpen)) viewer.classList.add('hide-log');
  if (validDeviceSize(prefs.deviceSize)) viewer.style.setProperty('--device-size', prefs.deviceSize);
  normalizeViewerVisibility();
  syncVisibilityButtons();
}

function prefValue(prefs, key, fallback) {
  return Object.prototype.hasOwnProperty.call(prefs, key) ? prefs[key] : fallback;
}

function saveViewerPrefs() {
  localStorage.setItem('androidViewerPrefs', JSON.stringify({
    layout: viewer.classList.contains('top') ? 'top' : 'side',
    hideDevice: viewer.classList.contains('hide-device'),
    hideLog: viewer.classList.contains('hide-log'),
    deviceSize: viewer.style.getPropertyValue('--device-size') || '',
  }));
}

function applyLayout(value) {
  const top = value === 'top';
  viewer.classList.toggle('top', top);
  layout.classList.toggle('active', top);
  const label = top ? 'Move emulator beside logcat' : 'Move emulator above logcat';
  layout.innerHTML = (top ? layoutSideIcon : layoutStackIcon) + 'Layout';
  layout.setAttribute('aria-label', label);
  layout.setAttribute('title', label);
  layout.dataset.tooltip = label;
}

function syncVisibilityButtons() {
  const deviceVisible = !viewer.classList.contains('hide-device');
  const logVisible = !viewer.classList.contains('hide-log');
  toggleDevice.classList.toggle('active', deviceVisible);
  toggleLog.classList.toggle('active', logVisible);
  toggleDevice.setAttribute('aria-pressed', String(deviceVisible));
  toggleLog.setAttribute('aria-pressed', String(logVisible));
}
function setDeviceVisible(visible) {
  viewer.classList.toggle('hide-device', !visible);
  if (visible) {
    ensureDeviceSize();
    startScreenStream();
  } else {
    stopScreenStream();
  }
  normalizeViewerVisibility(visible ? 'device' : 'log');
  syncVisibilityButtons();
}
function setLogVisible(visible) {
  viewer.classList.toggle('hide-log', !visible);
  normalizeViewerVisibility(visible ? 'log' : 'device');
  syncVisibilityButtons();
}
function normalizeViewerVisibility(preferred) {
  const wasHidden = viewer.classList.contains('hide-device');
  if (viewer.classList.contains('hide-device') && viewer.classList.contains('hide-log')) {
    if (preferred === 'log') viewer.classList.remove('hide-log');
    else viewer.classList.remove('hide-device');
  }
  if (!viewer.classList.contains('hide-device')) {
    ensureDeviceSize();
    if (wasHidden) startScreenStream();
  }
}
function validDeviceSize(value) {
  if (!value) return false;
  const number = Number.parseFloat(value);
  return Number.isFinite(number) && number >= 180 && number <= Math.max(window.innerWidth, window.innerHeight);
}
function ensureDeviceSize() {
  if (!validDeviceSize(viewer.style.getPropertyValue('--device-size'))) {
    viewer.style.setProperty('--device-size', '380px');
  }
}
function initButtonTooltips() {
  document.addEventListener('pointerover', (event) => {
    const target = tooltipTarget(event);
    if (target) showButtonTooltip(target);
  });
  document.addEventListener('pointerout', (event) => {
    const target = tooltipTarget(event);
    if (target && !target.contains(event.relatedTarget)) hideButtonTooltip();
  });
  document.addEventListener('focusin', (event) => {
    const target = tooltipTarget(event);
    if (target) showButtonTooltip(target);
  });
  document.addEventListener('focusout', (event) => {
    if (tooltipTarget(event)) hideButtonTooltip();
  });
  window.addEventListener('resize', hideButtonTooltip);
}
function tooltipTarget(event) {
  return event.target instanceof Element ? event.target.closest('[data-tooltip]') : null;
}
function showButtonTooltip(target) {
  if (!buttonTooltip || !target.dataset.tooltip) return;
  buttonTooltip.textContent = target.dataset.tooltip;
  buttonTooltip.classList.add('visible');
  positionButtonTooltip(target);
}
function hideButtonTooltip() {
  if (buttonTooltip) buttonTooltip.classList.remove('visible');
}
function positionButtonTooltip(target) {
  const gap = 8;
  const rect = target.getBoundingClientRect();
  const tooltipRect = buttonTooltip.getBoundingClientRect();
  const maxLeft = window.innerWidth - tooltipRect.width - gap;
  let left = rect.left + (rect.width - tooltipRect.width) / 2;
  let top = rect.bottom + gap;
  left = Math.max(gap, Math.min(maxLeft, left));
  if (top + tooltipRect.height > window.innerHeight - gap) {
    top = rect.top - tooltipRect.height - gap;
  }
  top = Math.max(gap, top);
  buttonTooltip.style.left = left + 'px';
  buttonTooltip.style.top = top + 'px';
}

filter.addEventListener('input', scheduleFilter);
filter.addEventListener('keyup', scheduleFilter);
filter.addEventListener('search', scheduleFilter);
level.addEventListener('change', applyFilters);
columnMenu.addEventListener('change', (event) => {
  if (!event.target.matches('input[data-column]')) return;
  applyColumn(event.target.dataset.column, event.target.checked);
  saveColumnPrefs();
});
deviceOptionsMenu.addEventListener('click', (event) => {
  if (event.target.closest('button')) setDeviceOptionsOpen(false);
});
logOptionsMenu.addEventListener('click', (event) => {
  if (event.target.closest('button')) setLogOptionsOpen(false);
});
document.addEventListener('click', (event) => {
  if (!deviceOptionsMenu.contains(event.target) && !deviceOptions.contains(event.target)) setDeviceOptionsOpen(false);
  if (!logOptionsMenu.contains(event.target) && !logOptions.contains(event.target)) setLogOptionsOpen(false);
});
document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  setDeviceOptionsOpen(false);
  setLogOptionsOpen(false);
});
window.addEventListener('resize', () => {
  queueResponsiveOverflow();
  if (deviceOptionsMenu.classList.contains('open')) positionDeviceOptionsMenu();
  if (logOptionsMenu.classList.contains('open')) positionLogOptionsMenu();
});
function applyMaxLines() {
  const wasAtEnd = isAtEnd();
  trimRows();
  trimRendered();
  updateStatus();
  if (autoScroll && wasAtEnd) scrollToEnd();
}
maxLines.addEventListener('input', applyMaxLines);
maxLines.addEventListener('change', applyMaxLines);
splitter.addEventListener('pointerdown', (event) => {
  event.preventDefault();
  splitter.setPointerCapture(event.pointerId);
  const rect = viewer.getBoundingClientRect();
  const top = viewer.classList.contains('top');
  let pendingMoveEvent = null;
  let moveFrame = null;
  function applyMove(moveEvent) {
    const raw = top ? moveEvent.clientY - rect.top : moveEvent.clientX - rect.left;
    const min = top ? 180 : 220;
    const max = (top ? rect.height : rect.width) - 180;
    const size = Math.max(min, Math.min(max, raw));
    viewer.style.setProperty('--device-size', size + 'px');
    queueResponsiveOverflow();
  }
  function move(moveEvent) {
    pendingMoveEvent = moveEvent;
    if (moveFrame !== null) return;
    moveFrame = requestAnimationFrame(() => {
      moveFrame = null;
      if (!pendingMoveEvent) return;
      applyMove(pendingMoveEvent);
      pendingMoveEvent = null;
    });
  }
  function stop() {
    if (moveFrame !== null) {
      cancelAnimationFrame(moveFrame);
      moveFrame = null;
    }
    if (pendingMoveEvent) {
      applyMove(pendingMoveEvent);
      pendingMoveEvent = null;
    }
    splitter.removeEventListener('pointermove', move);
    splitter.removeEventListener('pointerup', stop);
    splitter.removeEventListener('pointercancel', stop);
    saveViewerPrefs();
  }
  splitter.addEventListener('pointermove', move);
  splitter.addEventListener('pointerup', stop);
  splitter.addEventListener('pointercancel', stop);
});
function screenPoint(event, {clamp = false} = {}) {
  const rect = event.currentTarget.getBoundingClientRect();
  const width = event.currentTarget.videoWidth || event.currentTarget.naturalWidth || event.currentTarget.width || screenPixelWidth || event.currentTarget.clientWidth;
  const height = event.currentTarget.videoHeight || event.currentTarget.naturalHeight || event.currentTarget.height || screenPixelHeight || event.currentTarget.clientHeight;
  if (!rect.width || !rect.height || !width || !height) return;
  if (!clamp && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) return;
  const clientX = Math.max(rect.left, Math.min(rect.right, event.clientX));
  const clientY = Math.max(rect.top, Math.min(rect.bottom, event.clientY));
  return {
    x: Math.round((clientX - rect.left) * width / rect.width),
    y: Math.round((clientY - rect.top) * height / rect.height),
  };
}
function sendTap(point) {
  deviceFetch('/tap?x=' + encodeURIComponent(point.x) + '&y=' + encodeURIComponent(point.y));
}
function sendLongPress(point, duration) {
  const params = new URLSearchParams({
    x: point.x,
    y: point.y,
    duration: Math.max(screenLongPressMs, Math.min(3000, Math.round(duration))),
  });
  deviceFetch('/longpress?' + params.toString());
}
function sendSwipe(start, end, duration) {
  const params = new URLSearchParams({
    x1: start.x,
    y1: start.y,
    x2: end.x,
    y2: end.y,
    duration: Math.max(50, Math.min(3000, Math.round(duration))),
  });
  deviceFetch('/swipe?' + params.toString());
}
function sendSystemNavigationGesture(start, end, duration) {
  if (!isBottomUpSystemGesture(start, end)) return false;
  sendKeyEvent(duration >= screenSystemGestureOverviewMs ? 'KEYCODE_APP_SWITCH' : 'KEYCODE_HOME');
  return true;
}
function isBottomUpSystemGesture(start, end) {
  const height = screenDeviceHeight();
  const upward = start.y - end.y;
  const horizontal = Math.abs(end.x - start.x);
  return isBottomEdgePoint(start) && upward >= Math.max(96, height * screenSystemGestureMinDistanceRatio) && upward > horizontal;
}
function shouldDeferSystemGesture(gesture, point) {
  const upward = gesture.point.y - point.y;
  const horizontal = Math.abs(point.x - gesture.point.x);
  return isBottomEdgePoint(gesture.point) && upward > 0 && upward >= horizontal;
}
function isBottomEdgePoint(point) {
  const height = screenDeviceHeight();
  return point.y >= height - Math.max(48, height * screenSystemGestureBottomEdgeRatio);
}
function screenDeviceHeight() {
  return screenPixelHeight || screenConfig.height;
}
function createTouchForwarding(queueFetch) {
  let queue = [];
  let latestMove = null;
  let running = false;
  let lastMoveAt = 0;

  function enqueue(action, point) {
    if (action === 'MOVE') {
      latestMove = {action, point};
    } else {
      queue.push({action, point});
    }
    run();
  }

  async function run() {
    if (running) return;
    running = true;
    try {
      while (queue.length || latestMove) {
        let event;
        if (queue.length && !isTerminalTouch(queue[0].action)) {
          event = queue.shift();
        } else if (latestMove) {
          await waitForMoveSlot();
          event = latestMove;
          latestMove = null;
          lastMoveAt = performance.now();
        } else {
          event = queue.shift();
        }
        await sendTouch(queueFetch, event.action, event.point);
      }
    } finally {
      running = false;
      if (queue.length || latestMove) run();
    }
  }

  async function waitForMoveSlot() {
    const delay = screenMoveThrottleMs - (performance.now() - lastMoveAt);
    if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
  }

  return {
    down: (point) => enqueue('DOWN', point),
    move: (point) => enqueue('MOVE', point),
    up: (point) => enqueue('UP', point),
    cancel: (point) => enqueue('UP', point),
  };
}
function isTerminalTouch(action) {
  return action === 'UP';
}
async function sendTouch(queueFetch, action, point) {
  const params = new URLSearchParams({action, x: point.x, y: point.y});
  await queueFetch('/touch?' + params.toString());
}
function startScreenGesture(event) {
  if (event.button !== undefined && event.button !== 0) return;
  focusDevicePane();
  const point = screenPoint(event);
  if (!point) return;
  event.preventDefault();
  event.currentTarget.setPointerCapture?.(event.pointerId);
  screenGesture = {
    pointerId: event.pointerId,
    clientX: event.clientX,
    clientY: event.clientY,
    startedAt: performance.now(),
    point,
    lastPoint: point,
    live: false,
  };
}
function updateScreenGesture(event) {
  if (!screenGesture || screenGesture.pointerId !== event.pointerId) return;
  event.preventDefault();
  const point = screenPoint(event, {clamp: true});
  if (!point) return;
  screenGesture.lastPoint = point;
  if (!screenGesture.live) {
    const dx = event.clientX - screenGesture.clientX;
    const dy = event.clientY - screenGesture.clientY;
    if (Math.hypot(dx, dy) < screenTapSlopPx) return;
    if (shouldDeferSystemGesture(screenGesture, point)) {
      return;
    }
    screenGesture.live = true;
    touchForwarding.down(screenGesture.point);
  }
  touchForwarding.move(point);
}
function finishScreenGesture(event) {
  if (!screenGesture || screenGesture.pointerId !== event.pointerId) return;
  event.preventDefault();
  event.currentTarget.releasePointerCapture?.(event.pointerId);
  const start = screenGesture;
  screenGesture = null;
  const endPoint = screenPoint(event, {clamp: true});
  if (!endPoint) return;
  const duration = performance.now() - start.startedAt;
  if (!start.live && sendSystemNavigationGesture(start.point, endPoint, duration)) return;
  if (start.live) {
    touchForwarding.up(endPoint);
    return;
  }
  const dx = event.clientX - start.clientX;
  const dy = event.clientY - start.clientY;
  if (Math.hypot(dx, dy) < screenTapSlopPx) {
    if (duration >= screenLongPressMs) {
      sendLongPress(start.point, duration);
    } else {
      sendTap(endPoint);
    }
  } else {
    sendSwipe(start.point, endPoint, duration);
  }
}
function cancelScreenGesture(event) {
  if (screenGesture?.pointerId !== event.pointerId) return;
  event.currentTarget.releasePointerCapture?.(event.pointerId);
  const gesture = screenGesture;
  screenGesture = null;
  if (gesture.live) touchForwarding.cancel(gesture.lastPoint);
}
function initKeyboardForwarding(pane) {
  return createKeyboardForwarding(pane, deviceFetch);
}
function focusDevicePane() {
  if (viewer.classList.contains('hide-device')) return;
  keyboardForwarding.focus();
}
function sendKeyEvent(key) {
  keyboardForwarding.sendKeyEvent(key);
}
function markScreenReady() {
  screenReady = true;
  screenPixelWidth = screen.videoWidth || screen.naturalWidth || screen.width || screenPixelWidth;
  screenPixelHeight = screen.videoHeight || screen.naturalHeight || screen.height || screenPixelHeight;
  setViewerReady();
  hideScreenStatus();
  setConnectionLost(false);
}
function updateCanvasScreenSize(canvas) {
  screenPixelWidth = canvas.width || screenPixelWidth;
  screenPixelHeight = canvas.height || screenPixelHeight;
}
function screenVideoUrl() {
  return '/screen.mp4?t=' + Date.now();
}
function h264StreamUrl() {
  return '/screen.h264?t=' + Date.now();
}
function refreshVideo() {
  if (screen.tagName !== 'VIDEO' || viewer.classList.contains('hide-device')) return;
  if (!screen.currentSrc && !screen.src) {
    screen.src = screenVideoUrl();
    screen.play().catch(() => {});
    return;
  }
  if (preloadVideo) preloadVideo.remove();
  const next = createScreenVideo();
  preloadVideo = next;
  next.style.display = 'none';
  next.addEventListener('loadeddata', () => {
    if (screen.tagName !== 'VIDEO' || preloadVideo !== next) {
      next.remove();
      return;
    }
    preloadVideo = null;
    screen.pause();
    screen.replaceWith(next);
    screen = next;
    screen.style.display = '';
    attachScreenEvents(screen);
    markScreenReady();
    screen.play().catch(() => {});
  }, {once: true});
  next.addEventListener('error', () => {
    if (preloadVideo === next) {
      next.remove();
      preloadVideo = null;
    }
    handleScreenError();
  }, {once: true});
  screen.parentNode.appendChild(next);
  next.src = screenVideoUrl();
  next.play().catch(() => {});
}
function createScreenVideo() {
  const video = document.createElement('video');
  video.id = 'screen';
  video.autoplay = true;
  video.muted = true;
  video.playsInline = true;
  video.setAttribute('playsinline', '');
  return video;
}
function startCurrentVideo() {
  if (screen.tagName !== 'VIDEO' || viewer.classList.contains('hide-device')) return;
  screen.src = screenVideoUrl();
  screen.play().catch(() => {});
}
function fallbackToVideo() {
  setScreenLoading('Loading emulator screen', true);
  stopScreenStream();
  if (screen.tagName === 'VIDEO') {
    refreshVideo();
    return;
  }
  if (screen.tagName === 'IMG') {
    refreshImage();
    return;
  }
  const video = createScreenVideo();
  screen.replaceWith(video);
  screen = video;
  screenPixelWidth = screenConfig.width;
  screenPixelHeight = screenConfig.height;
  attachScreenEvents(screen);
  startCurrentVideo();
}
function refreshImage() {
  if (screen.tagName !== 'IMG' || viewer.classList.contains('hide-device')) return;
  clearTimeout(imageRefreshTimer);
  if (!isScreenErrorVisible()) setScreenLoading('Loading screenshot fallback');
  screen.src = '/screen.png?t=' + Date.now();
}
function startScreenStream() {
  if (!screenReady) setScreenLoading('Loading emulator screen', true);
  if (screenConfig.backend === 'scrcpy' && screenConfig.scrcpyAvailable) {
    h264Stream.start();
  } else if (screen.tagName === 'IMG') {
    refreshImage();
  } else {
    refreshVideo();
  }
}
function stopScreenStream() {
  h264Stream.stop();
  clearTimeout(imageRefreshTimer);
  imageRefreshTimer = null;
  if (screen.tagName === 'VIDEO') {
    screen.pause();
    screen.removeAttribute('src');
    screen.load();
    screenReady = false;
  }
  if (preloadVideo) {
    preloadVideo.remove();
    preloadVideo = null;
  }
}
async function h264Config() {
  if (!('VideoDecoder' in window) || !window.ReadableStream) return null;
  const config = {
    codec: 'avc1.42C029',
    codedWidth: screenConfig.width,
    codedHeight: screenConfig.height,
    optimizeForLatency: true,
    avc: {format: 'annexb'},
  };
  try {
    const support = await VideoDecoder.isConfigSupported(config);
    return support.supported ? config : null;
  } catch {
    return null;
  }
}
class H264StreamController {
  constructor() {
    this.controller = null;
    this.decoder = null;
    this.generation = 0;
  }

  stop() {
    this.generation++;
    if (this.controller) this.controller.abort();
    this.controller = null;
    this.closeDecoder();
  }

  closeDecoder() {
    if (!this.decoder) return;
    try {
      this.decoder.close();
    } catch {
    }
    this.decoder = null;
  }

  async start() {
    if (viewer.classList.contains('hide-device')) return;
    if (!screenReady) setScreenLoading('Loading emulator screen', true);
    this.stop();
    const currentGeneration = this.generation;
    this.controller = new AbortController();
    const config = await h264Config();
    if (currentGeneration !== this.generation) return;
    if (!config) {
      fallbackToVideo();
      return;
    }
    this.decoder = this.createDecoder(config);
    try {
      await this.consume(this.decoder, currentGeneration);
      this.reconnect(currentGeneration);
    } catch (error) {
      if (error.name === 'AbortError' || currentGeneration !== this.generation) return;
      console.warn('H264 stream failed', error);
      setConnectionLost(true);
      fallbackToVideo();
    }
  }

  createDecoder(config) {
    const replacingScreen = screen.tagName !== 'CANVAS';
    const canvas = replacingScreen ? document.createElement('canvas') : screen;
    canvas.id = 'screen';
    if (replacingScreen) {
      canvas.width = config.codedWidth;
      canvas.height = config.codedHeight;
      screen.replaceWith(canvas);
      screen = canvas;
      attachScreenEvents(screen);
    }
    const context = canvas.getContext('2d', {alpha: false});
    let firstFrame = true;
    const nextDecoder = new VideoDecoder({
      output(frame) {
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth;
          canvas.height = frame.displayHeight;
        }
        updateCanvasScreenSize(canvas);
        context.drawImage(frame, 0, 0, canvas.width, canvas.height);
        frame.close();
        if (firstFrame) {
          firstFrame = false;
          markScreenReady();
        }
      },
      error(error) {
        console.warn('H264 decoder failed', error);
        setConnectionLost(true);
        fallbackToVideo();
      },
    });
    nextDecoder.configure(config);
    return nextDecoder;
  }

  async consume(activeDecoder, currentGeneration) {
    const response = await fetch(h264StreamUrl(), {cache: 'no-store', signal: this.controller.signal});
    if (!response.ok || !response.body) throw new Error('H264 stream unavailable');
    setConnectionLost(false);
    const reader = response.body.getReader();
    const state = {buffer: new Uint8Array(0), accessUnit: [], hasSlice: false, timestamp: 0};
    while (true) {
      const {value, done} = await reader.read();
      if (currentGeneration !== this.generation || done) break;
      appendH264Chunk(activeDecoder, state, value);
    }
    if (currentGeneration === this.generation && state.accessUnit.length) {
      state.timestamp = decodeAccessUnit(activeDecoder, state.accessUnit, state.timestamp);
    }
  }

  reconnect(currentGeneration) {
    if (currentGeneration !== this.generation || viewer.classList.contains('hide-device')) return;
    setConnectionLost(true);
    setTimeout(() => this.start(), 500);
  }
}
h264Stream = new H264StreamController();
function appendH264Chunk(decoder, state, value) {
  state.buffer = appendBytes(state.buffer, value);
  const parsed = completeNals(state.buffer);
  state.buffer = parsed.remaining;
  for (const nal of parsed.nals) {
    const type = h264NalType(nal);
    const isSlice = type === 1 || type === 5;
    if ((type === 9 && state.hasSlice) || (isSlice && state.hasSlice && h264FirstMbInSlice(nal) === 0)) {
      state.timestamp = decodeAccessUnit(decoder, state.accessUnit, state.timestamp);
      state.accessUnit = [];
      state.hasSlice = false;
    }
    state.accessUnit.push(nal);
    if (isSlice) state.hasSlice = true;
  }
}
function appendBytes(a, b) {
  const out = new Uint8Array(a.length + b.length);
  out.set(a);
  out.set(b, a.length);
  return out;
}
function completeNals(buffer) {
  const starts = [];
  for (let i = 0; i < buffer.length - 3; i++) {
    if (buffer[i] === 0 && buffer[i + 1] === 0 && (buffer[i + 2] === 1 || (buffer[i + 2] === 0 && buffer[i + 3] === 1))) {
      starts.push(i);
      if (buffer[i + 2] === 0) i++;
    }
  }
  if (starts.length < 2) return {nals: [], remaining: buffer};
  const nals = [];
  for (let i = 0; i < starts.length - 1; i++) {
    nals.push(buffer.slice(starts[i], starts[i + 1]));
  }
  return {nals, remaining: buffer.slice(starts[starts.length - 1])};
}
function h264NalType(nal) {
  const offset = nal[2] === 1 ? 3 : 4;
  return nal[offset] & 0x1f;
}
function h264FirstMbInSlice(nal) {
  const offset = (nal[2] === 1 ? 3 : 4) + 1;
  const bits = new H264BitReader(nal.subarray(offset));
  return bits.readUnsignedExpGolomb();
}
class H264BitReader {
  constructor(data) {
    this.data = data;
    this.bit = 0;
  }
  readBit() {
    const byte = this.data[this.bit >> 3] || 0;
    return (byte >> (7 - (this.bit++ & 7))) & 1;
  }
  readUnsignedExpGolomb() {
    let zeros = 0;
    while (this.bit < this.data.length * 8 && this.readBit() === 0) zeros++;
    let value = 1;
    for (let i = 0; i < zeros; i++) value = (value << 1) | this.readBit();
    return value - 1;
  }
}
function decodeAccessUnit(decoder, nals, timestamp) {
  const size = nals.reduce((sum, nal) => sum + nal.length, 0);
  const data = new Uint8Array(size);
  let offset = 0;
  let key = false;
  for (const nal of nals) {
    data.set(nal, offset);
    offset += nal.length;
    const type = h264NalType(nal);
    if (type === 5 || type === 7) key = true;
  }
  decoder.decode(new EncodedVideoChunk({
    type: key ? 'key' : 'delta',
    timestamp,
    duration: 33333,
    data,
  }));
  return timestamp + 33333;
}
function handleScreenError() {
  if (screen.tagName === 'VIDEO') {
    setScreenLoading('Loading screenshot fallback', true);
    const image = document.createElement('img');
    image.id = 'screen';
    image.alt = 'Android emulator screen';
    screen.replaceWith(image);
    screen = image;
    screenPixelWidth = screenConfig.width;
    screenPixelHeight = screenConfig.height;
    attachScreenEvents(image);
    refreshImage();
    return;
  }
  setConnectionLost(true);
  setScreenError('Emulator screen unavailable', true);
  if (screen.tagName === 'IMG' && !viewer.classList.contains('hide-device')) imageRefreshTimer = setTimeout(refreshImage, 500);
}
function attachScreenEvents(element) {
  element.addEventListener('pointerdown', startScreenGesture);
  element.addEventListener('pointermove', updateScreenGesture);
  element.addEventListener('pointerup', finishScreenGesture);
  element.addEventListener('pointercancel', cancelScreenGesture);
  element.addEventListener('contextmenu', (event) => event.preventDefault());
  element.addEventListener('load', () => {
    markScreenReady();
    if (element.tagName === 'IMG' && !viewer.classList.contains('hide-device')) {
      imageRefreshTimer = setTimeout(refreshImage, 400);
    }
  });
  element.addEventListener('loadeddata', markScreenReady);
  element.addEventListener('ended', refreshVideo);
  element.addEventListener('error', handleScreenError);
}
setTheme(savedTheme() || defaultTheme(), Boolean(savedTheme()));
log.classList.add('nowrap');
loadColumnPrefs();
attachScreenEvents(screen);
loadViewerPrefs();
initResponsiveOverflow();
initButtonTooltips();
startScreenStream();
log.addEventListener('scroll', () => {
  if (programmaticScroll) return;
  if (isAtEnd()) {
    autoScroll = true;
    auto.classList.add('active');
  } else if (autoScroll) {
    autoScroll = false;
    auto.classList.remove('active');
  }
});

const initialLimit = maxLineLimit() || 5000;
const events = new EventSource('/events?limit=' + encodeURIComponent(initialLimit));
events.onopen = () => {
  setConnectionLost(false);
  updateStatus();
};
events.onerror = () => {
  setConnectionLost(true);
  updateStatus();
};
events.onmessage = (event) => {
  if (!viewerReady) setViewerReady();
  if (connectionLost) setConnectionLost(false);
  const row = JSON.parse(event.data);
  row.level = row.level || lineLevel(row.text);
  enqueue(row);
};
