self.addEventListener('fetch', event => {
  if (event.request.mode !== 'navigate') return;
  event.respondWith(fetch(event.request).catch(() => new Response(
    '<!doctype html><meta charset="utf-8"><title>Offline</title><p>Agentopolis is offline. Reconnect and try again.</p>',
    { headers: { 'Content-Type': 'text/html; charset=utf-8' } }
  )));
});

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (_) {}
  const title = data.title || 'Agentopolis';
  const body = data.body || '';
  const url = typeof data.url === 'string' && data.url.startsWith('/city/') ? data.url : '/city/';
  event.waitUntil(self.registration.showNotification(title, {body, data: {url}}));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const url = event.notification.data && event.notification.data.url;
  const target = typeof url === 'string' && url.startsWith('/city/') ? url : '/city/';
  event.waitUntil(clients.openWindow(target));
});
