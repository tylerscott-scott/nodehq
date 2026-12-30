// Keep the deadline through body parsing. Older WebKit has AbortController
// but cannot compose a view's cancellation signal with a timeout.
export async function fetchStats(url, parent) {
  async function read(signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) throw new Error("Stats unavailable");
    return {data: await response.json(), headers: response.headers};
  }

  if (AbortSignal.any && AbortSignal.timeout) {
    return read(AbortSignal.any([parent, AbortSignal.timeout(9000)]));
  }
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (parent.aborted) abort();
  else parent.addEventListener("abort", abort, {once: true});
  const deadline = setTimeout(abort, 9000);
  try {
    return await read(controller.signal);
  } finally {
    clearTimeout(deadline);
    parent.removeEventListener("abort", abort);
  }
}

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
