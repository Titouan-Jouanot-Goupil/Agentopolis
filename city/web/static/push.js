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
  box.querySelector('[data-push-enable]').addEventListener('click', async () => {
    try {
      if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window))
        throw new Error('Push notifications are not supported by this browser.');
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error('Notification permission was not granted.');
      const registration = await navigator.serviceWorker.ready;
      const {publicKey} = await (await fetch(`${base}/push/key`, {credentials: 'same-origin'})).json();
      const subscription = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: b64(publicKey)});
      await formPost('/push/subscribe', {subscription: JSON.stringify(subscription)});
      tell('Notifications enabled.');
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
      tell('Notifications disabled.');
    } catch (error) { tell(error.message); }
  });
  box.querySelector('[data-push-test]').addEventListener('click', async () => {
    try { await formPost('/push/test'); tell('Test notification sent.'); }
    catch (error) { tell(error.message); }
  });
})();
