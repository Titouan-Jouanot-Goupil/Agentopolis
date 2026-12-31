(() => {
  const box = document.querySelector('#phone-notifications');
  if (!box) return;
  const base = box.dataset.base;
  const csrf = box.dataset.csrf;
  const status = box.querySelector('[data-push-status]');
  const formPost = async (path, values = {}) => {
    const body = new URLSearchParams({csrf, ...values});
    const response = await fetch(`${base}${path}`, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body});
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    return response.json();
  };
  const b64 = value => Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4)), c => c.charCodeAt(0));
  const tell = text => { status.textContent = text; };
  const withTimeout = (promise, ms, message) => Promise.race([promise,
    new Promise((_, reject) => setTimeout(() => reject(new Error(message)), ms))]);
  box.querySelector('[data-push-enable]').addEventListener('click', async () => {
    try {
      if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window))
        throw new Error(cityText('Push notifications are not supported here. On iPhone, open the city from its Home Screen app (iOS 16.4 or later).'));
      tell(cityText('Asking for permission...'));
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error(permission === 'denied'
        ? cityText('Notifications are blocked for this site: allow them in the browser or phone settings, then press Enable again.')
        : cityText('Notification permission was not granted.'));
      tell(cityText('Preparing the service worker...'));
      const registration = await withTimeout(navigator.serviceWorker.ready, 10000,
        cityText('The service worker is not active yet: reload the page, then press Enable again.'));
      tell(cityText('Registering this phone...'));
      const {publicKey} = await (await fetch(`${base}/push/key`, {credentials: 'same-origin'})).json();
      const subscription = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64(publicKey)});
      await formPost('/push/subscribe', {subscription: JSON.stringify(subscription)});
      tell(cityText('Notifications enabled on this phone. Press "Send test" to check.'));
    } catch (error) { tell(error.message); }
  });
  box.querySelector('[data-push-disable]').addEventListener('click', async () => {
    try {
      const registration = await navigator.serviceWorker.ready;
      const subscription = await registration.pushManager.getSubscription();
      if (subscription) {
        await formPost('/push/unsubscribe', {endpoint: subscription.endpoint});
        await subscription.unsubscribe();
      }
      tell(cityText('Notifications disabled.'));
    } catch (error) { tell(error.message); }
  });
  box.querySelector('[data-push-test]').addEventListener('click', async () => {
    try { const r = await formPost('/push/test'); tell(r.message || cityText('Test sent.')); }
    catch (error) { tell(error.message); }
  });
})();
