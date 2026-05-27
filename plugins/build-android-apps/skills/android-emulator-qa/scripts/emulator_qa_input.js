const keyboardKeyEvents = typeof __KEYBOARD_KEY_EVENTS__ === 'undefined' ? {} : __KEYBOARD_KEY_EVENTS__;

function createKeyboardForwarding(pane, queueFetch) {
  const sink = createKeyboardSink(pane);
  bindKeyboardFocus(pane, sink);
  bindKeyboardInputEvents(sink, queueFetch);
  return {
    focus: () => sink.focus({preventScroll: true}),
    sendKeyEvent: (key) => queueFetch('/keyevent?key=' + encodeURIComponent(key)),
  };
}

function createKeyboardSink(pane) {
  const sink = document.createElement('textarea');
  sink.setAttribute('aria-hidden', 'true');
  sink.autocapitalize = 'off';
  sink.autocomplete = 'off';
  sink.autocorrect = 'off';
  sink.spellcheck = false;
  sink.tabIndex = -1;
  sink.style.position = 'absolute';
  sink.style.inlineSize = '1px';
  sink.style.blockSize = '1px';
  sink.style.opacity = '0';
  sink.style.pointerEvents = 'none';
  sink.style.left = '-1000px';
  sink.style.top = '-1000px';
  pane.appendChild(sink);
  return sink;
}

function createDeviceRequestQueue() {
  let queue = Promise.resolve();
  return (url, after = null) => {
    queue = queue
      .catch(() => {})
      .then(() => fetch(url, {cache: 'no-store'}))
      .then((response) => {
        if (!response.ok) throw new Error('device input failed');
      })
      .catch(() => {})
      .finally(() => {
        if (after) after();
      });
    return queue;
  };
}

function bindKeyboardFocus(pane, sink) {
  function markFocused() {
    pane.classList.add('keyboard-focused');
  }
  function markBlurred() {
    if (document.activeElement !== pane && document.activeElement !== sink) {
      pane.classList.remove('keyboard-focused');
    }
  }
  pane.addEventListener('focus', () => {
    markFocused();
    sink.focus({preventScroll: true});
  });
  pane.addEventListener('blur', () => {
    setTimeout(markBlurred, 0);
  });
  sink.addEventListener('focus', markFocused);
  sink.addEventListener('blur', () => {
    setTimeout(markBlurred, 0);
  });
}

function bindKeyboardInputEvents(sink, queueFetch) {
  function sendText(text) {
    const chars = Array.from(text.replace(/[\x00-\x1f\x7f]/g, ' '));
    for (let index = 0; index < chars.length; index += 64) {
      queueFetch('/text?text=' + encodeURIComponent(chars.slice(index, index + 64).join('')));
    }
  }
  sink.addEventListener('keydown', (event) => {
    if (event.isComposing || event.keyCode === 229) return;
    const altGraph = event.getModifierState?.('AltGraph') ?? false;
    if (event.metaKey || (event.ctrlKey && !altGraph) || (event.altKey && !altGraph && event.key.length !== 1)) return;
    const keyCode = keyboardKeyEvents[event.key];
    if (keyCode) {
      event.preventDefault();
      queueFetch('/keyevent?key=' + encodeURIComponent(keyCode));
      return;
    }
    if (event.key.length === 1) {
      event.preventDefault();
      sendText(event.key);
    }
  });
  sink.addEventListener('input', () => {
    if (!sink.value) return;
    sendText(sink.value);
    sink.value = '';
  });
}
