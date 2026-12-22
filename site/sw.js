/* Outcast service worker: keeps the last page, forecast, road report and viewed region maps on the device, so the
   site opens offline. The network always wins when it answers in time; the saved copy is the fallback. The big
   lower-48 map set and the camera pictures are not saved. */
const CACHE = 'outcast-1';
const SHELL = ['./', 'wxmap.js', 'data.json', 'maps/roads.json', 'maps/cams.json', 'maps/manifest.json', 'manifest.webmanifest', 'icon-192.png'];
const FONTS = /^https:\/\/fonts\.(googleapis|gstatic)\.com\//;

self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => Promise.allSettled(SHELL.map(u => c.add(u)))));
});
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('outcast-') && k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));

const saved = r => new Response(r.body, {status: r.status, headers: {...Object.fromEntries(r.headers), 'x-outcast-saved': '1'}});

async function answer(req, key, wait, keepAlive) {
  const cache = await caches.open(CACHE);
  const net = fetch(req).then(async r => { if (r.ok) await cache.put(key, r.clone()); return r; });
  keepAlive(net.catch(() => {}));
  const old = await cache.match(key);
  if (!old) return net;
  const late = new Promise(ok => setTimeout(ok, wait));
  const first = await Promise.race([net.catch(() => null), late]);
  return first && first.ok ? first : saved(old);
}

self.addEventListener('fetch', e => {
  const req = e.request, u = new URL(req.url), root = self.registration.scope;
  if (req.method !== 'GET') return;
  if (FONTS.test(req.url)) { // fonts never change under one address
    e.respondWith(caches.match(req).then(r => r || fetch(req).then(async x => { if (x.ok) (await caches.open(CACHE)).put(req, x.clone()); return x; })));
    return;
  }
  if (!u.href.startsWith(root) || u.pathname.includes('/maps/us/') || u.pathname.includes('/emails/')) return;
  const page = req.mode === 'navigate';
  // the page itself gets 3 seconds, data 12: the page already shows the saved forecast while it waits
  e.respondWith(answer(req, page ? root : u.origin + u.pathname, page ? 3000 : 12000, p => e.waitUntil(p)));
});
