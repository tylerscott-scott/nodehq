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
