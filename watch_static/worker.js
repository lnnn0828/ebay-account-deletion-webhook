self.addEventListener("push", (event) => {
  if (!event.data) return;
  const data = event.data.json();
  event.waitUntil((async () => {
    await self.registration.showNotification(data.title, {
      body: data.body,
      tag: data.tag,
      data: { url: data.url },
    });
    try {
      await fetch("/api/shown", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ receipt: data.receipt }),
      });
    } catch {
      // The notification remains visible if the local server is offline.
    }
  })());
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(event.notification.data.url, self.location.origin);
  const isEbay = url.protocol === "https:" &&
    (url.hostname === "ebay.com" || url.hostname.endsWith(".ebay.com"));
  if (isEbay || (url.origin === self.location.origin && url.pathname === "/demo/listing")) {
    event.waitUntil(self.clients.openWindow(url.href));
  }
});
