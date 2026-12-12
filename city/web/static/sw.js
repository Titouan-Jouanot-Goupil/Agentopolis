self.addEventListener('fetch', event => {
  if (event.request.mode !== 'navigate') return;
  event.respondWith(fetch(event.request).catch(() => new Response(
    '<!doctype html><meta charset="utf-8"><title>Offline</title><p>Agentopolis is offline. Reconnect and try again.</p>',
    { headers: { 'Content-Type': 'text/html; charset=utf-8' } }
  )));
});
