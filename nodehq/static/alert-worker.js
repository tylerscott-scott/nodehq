// Notifications only. Never cache or intercept dashboard requests.
self.addEventListener("notificationclick", event => {
  event.notification.close();
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const dashboard = windows.find(client => {
      const url = new URL(client.url);
      return url.pathname === "/" && url.searchParams.getAll("demo").every(value => /^(0|false|no|off|f|n)$/i.test(value));
    });
    if (dashboard) return dashboard.focus();
    return self.clients.openWindow("/");
  })());
});
