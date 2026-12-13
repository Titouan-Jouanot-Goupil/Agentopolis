if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/city/sw.js', { scope: '/city/' }).catch(() => {});
}

let installPrompt;
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault();
  installPrompt = event;
  const button = document.querySelector('[data-install-app]');
  if (button) button.hidden = false;
});
document.addEventListener('click', async event => {
  const button = event.target.closest('[data-install-app]');
  if (!button || !installPrompt) return;
  installPrompt.prompt();
  await installPrompt.userChoice;
  installPrompt = null;
  button.hidden = true;
});
