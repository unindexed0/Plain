/* Only public, fixed UI assets. No account response or authenticated HTML enters Cache Storage. */
"use strict";
const CACHE = "plain-offline-notes-shell-v1";
const ASSETS = new Map([
  ["index.html", "text/html"],
  ["offline.css", "text/css"],
  ["offline.js", "javascript"]
].map(([name, type]) => [new URL(name, self.registration.scope).href, type]));

async function publicAsset(cache, url) {
  const response = await fetch(url, {credentials: "omit", cache: "no-store", redirect: "error"});
  const media = response.headers.get("Content-Type") || "";
  if (!response.ok || response.url !== url || !media.toLowerCase().includes(ASSETS.get(url)))
    throw new Error("Public offline asset unavailable");
  const clean = new Response(await response.arrayBuffer(), {headers: {
    "Content-Type": media,
    "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"
  }});
  await cache.put(url, clean.clone());
  return clean;
}

self.addEventListener("install", event => event.waitUntil(caches.open(CACHE).then(cache =>
  Promise.all(Array.from(ASSETS.keys(), url => publicAsset(cache, url))).then(() => self.skipWaiting())
)));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  const req = event.request;
  if (req.method !== "GET" || !ASSETS.has(req.url)) return;
  event.respondWith(caches.open(CACHE).then(async cache => {
    try {
      return await publicAsset(cache, req.url);
    } catch (_) {
      return await cache.match(req.url) || Response.error();
    }
  }));
});
