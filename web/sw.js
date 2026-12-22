const VERSION = '13-tianshu';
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

const validNotice=id=>typeof id==='string'&&/^[a-zA-Z0-9_-]{1,128}$/.test(id);
const windows=()=>self.clients.matchAll({type:'window',includeUncontrolled:true});
self.addEventListener('push',event=>event.waitUntil((async()=>{
  let x;
  try{x=event.data.json()}catch{return}
  if(!validNotice(x?.id)||x.silent||x.dismissed||x.read_at||x.category==='relay'||x.action?.kind==='relay')return;
  const pages=await windows();
  if(pages.some(p=>p.visibilityState==='visible'&&p.focused))return;
  const tag='hub-'+x.id,icon='/icon-192.png?v='+VERSION;
  const opts={body:String(x.body||'').slice(0,240),tag,icon,badge:icon,data:{id:x.id},renotify:true,
    timestamp:Math.round((x.created_at||Date.now()/1000)*1000),
    requireInteraction:x.severity==='error'||x.category==='attention'};
  const showOnce=async()=>{
    if(self.registration.getNotifications&&(await self.registration.getNotifications({tag}).catch(()=>[])).length)return;
    await self.registration.showNotification(String(x.title||'天枢').slice(0,120),opts);
  };
  await (navigator.locks?navigator.locks.request(tag,showOnce):showOnce());
  if(Number.isInteger(x.unread))await navigator.setAppBadge?.(x.unread)?.catch(()=>{});
})()));
self.addEventListener('notificationclick',event=>{
  event.notification.close();
  event.waitUntil((async()=>{
    const id=event.notification.data?.id;
    if(!validNotice(id))return;
    const pages=await windows();
    const page=pages.find(p=>p.focused)||pages[0];
    if(page){
      try{await page.focus();page.postMessage({type:'hub-notification',id});return}catch{}
    }
    await self.clients.openWindow('/?notification='+encodeURIComponent(id));
  })());
});
