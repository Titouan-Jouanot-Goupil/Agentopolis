// The scripts' own texts, in the page's language (city/web/i18n.py SCRIPT_TEXTS).
window.cityText = (text) => {
  const block = document.getElementById("script-texts");
  return (block && JSON.parse(block.textContent)[text]) || text;
};

// A tab nobody looks at asks for nothing: its refreshes start again with the tab.
document.addEventListener('htmx:beforeRequest', event => {
  if (document.hidden && event.detail.requestConfig.verb === 'get'
      && /every /.test(event.detail.elt.getAttribute('hx-trigger') || '')) event.preventDefault();
});

// A block that refreshes itself is a new copy each time: the keyboard focus goes to the link or
// button at the same place in it, when it is still the same one.
const focusStops = () => [...document.querySelectorAll('a[href], button, summary')];
const sameStop = el => [el.tagName, el.getAttribute('href'), el.form?.getAttribute('action'), el.value].join('|');
let focusLeft = null;
document.addEventListener('htmx:beforeSwap', event => {
  const active = document.activeElement;
  const index = event.detail.target?.contains(active) ? focusStops().indexOf(active) : -1;
  focusLeft = index < 0 ? null : { index, name: sameStop(active) };
});
document.addEventListener('htmx:afterSwap', () => {
  const el = focusLeft && document.activeElement === document.body ? focusStops()[focusLeft.index] : null;
  if (el && sameStop(el) === focusLeft.name) el.focus({ preventScroll: true });
  focusLeft = null;
});

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/city/sw.js', { scope: '/city/' }).catch(() => {});
}

let installPrompt;
const installButtons = document.querySelectorAll('[data-install-app]');
const installSteps = document.querySelector('#install-steps');
const standaloneMedia = window.matchMedia('(display-mode: standalone)');

function isInstalled() {
  return standaloneMedia.matches || navigator.standalone === true;
}

function installInstructions() {
  const ua = navigator.userAgent;
  if (/iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)) {
    return 'ios-safari';
  }
  if (/Android/i.test(ua) && /Firefox/i.test(ua)) return 'android-firefox';
  if (/Android/i.test(ua)) return 'android-chrome';
  return 'desktop';
}

if (installSteps) {
  const instructions = installInstructions();
  installSteps.querySelectorAll('[data-install-steps]').forEach(step => {
    step.hidden = step.dataset.installSteps !== instructions;
  });
}

installButtons.forEach(button => { button.hidden = isInstalled(); });

window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault();
  installPrompt = event;
  installButtons.forEach(button => { button.hidden = isInstalled(); });
});

window.addEventListener('appinstalled', () => {
  installPrompt = null;
  installButtons.forEach(button => { button.hidden = true; });
});

document.addEventListener('click', async event => {
  const previewLink = event.target.closest('a[data-preview-standalone]');
  if (previewLink && isInstalled()) {
    event.preventDefault();
    previewLink.removeAttribute('target');
    window.location.assign(previewLink.dataset.previewStandalone);
    return;
  }
  const button = event.target.closest('[data-install-app]');
  if (!button) return;
  event.preventDefault();
  if (installPrompt) {
    installPrompt.prompt();
    await installPrompt.userChoice;
    return;
  }
  if (installSteps) installSteps.showPopover();
});
