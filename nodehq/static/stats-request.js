let sequence = 0;
export function startStatsRequest() {
  return {order: ++sequence, mono: performance.now(), wall: Date.now()};
}

export function remainingMs(deadline) {
  return Math.min(deadline.mono - performance.now(), deadline.wall - Date.now());
}

// Cover the body as well as the headers. A stalled transport may ignore abort.
export async function requestHardware(fetchResponse, started, controller = new AbortController()) {
  const {signal} = controller;
  const deadline = {mono: started.mono + 3000, wall: started.wall + 3000};
  const check = () => {
    if (remainingMs(deadline) <= 0) controller.abort();
  };
  const timer = setTimeout(() => controller.abort(), 3000);
  document.addEventListener("visibilitychange", check);
  window.addEventListener("pageshow", check);
  try {
    const cancelled = new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), {once: true});
    });
    const read = async () => {
      const response = await fetchResponse(signal);
      if (!response.ok) throw new Error("Hardware request failed");
      return response.json();
    };
    const data = await Promise.race([read(), cancelled]);
    check();
    if (signal.aborted) throw signal.reason;
    return data;
  } finally {
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", check);
    window.removeEventListener("pageshow", check);
  }
}
