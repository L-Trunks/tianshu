const VERSION = '9-tianshu';
const icons = new Set(['/icon.svg','/icon-192.png','/icon-512.png']);
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => {
  const req = event.request, url = new URL(req.url);
  if (url.origin !== self.location.origin || req.method !== 'GET') return;
  if (icons.has(url.pathname)) {
    url.searchParams.set('v', VERSION);
    event.respondWith(fetch(url, {cache:'no-store'}));
  } else if (req.mode === 'navigate') {
    event.respondWith(fetch(req).catch(() => new Response(
      '<meta charset="utf-8"><meta name="viewport" content="width=device-width"><meta name="theme-color" content="#09090B"><meta name="color-scheme" content="dark light"><p>暂时连不上主机。已派发的任务仍在主机运行。请确认网络和主机地址后重试。</p><a href="/">重新连接</a>',
      {headers:{'Content-Type':'text/html;charset=utf-8'}}
    )));
  }
});
