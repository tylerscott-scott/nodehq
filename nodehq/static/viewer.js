// Keep restored tabs, device menus and keyboard search on the same read-only views.
const views = new Map([
  ["connections", ["Connections", "Fleet overview"]],
  ["local-ai", ["Local AI", "Generation speed and history"]],
  ["constellation", ["Tailnet Constellation", "Peer routes and latency"]],
  ["services", ["Services", "Service health and render progress"]],
]);

export function viewerCanOpen(tab) {
  // The fleet panel shows an access notice without making an admin request.
  return tab === "ai-fleet" || views.has(tab);
}

export function viewerActions(switchTab, localAIHidden, tabs = views.keys()) {
  return Array.from(tabs)
    .filter(tab => tab !== "local-ai" || !localAIHidden)
    .map(tab => {
      const [title, sub] = views.get(tab);
      return { id: "view:" + tab, title, sub, category: "View", run: () => switchTab(tab) };
    });
}

export function initViewer() {
  document.body.classList.add("viewer");
  document.getElementById("viewer-pill").hidden = false;
  for (const el of document.querySelectorAll("[data-tab], [data-jump], [data-panel]")) {
    const tab = el.dataset.tab || el.dataset.jump || el.dataset.panel;
    if (!viewerCanOpen(tab)) el.hidden = true;
  }
  for (const id of ["activity-open", "settings-open-btn", "quick-upload-btn", "theme-cycle-btn", "mob-theme-btn", "speedtest-card", "wol-device-btn"]) {
    document.getElementById(id).hidden = true;
  }
  document.querySelector("#side-constellation-card .side-k").textContent = "Peer routes and latency";
  document.querySelector("#panel-services .hero-sub").textContent = "Local service health";
  document.getElementById("focus-node-sub").textContent = "Select a device to see its connection status.";
}
