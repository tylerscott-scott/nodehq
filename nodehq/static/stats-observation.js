let sequence = 0;
export function startStatsRequest() {
  return {order: ++sequence, mono: performance.now(), wall: Date.now()};
}

// Fleet, polls and update details can all return the same cached sample.
// Only compare helper clocks within a pairing. A late repeat can shorten
// freshness even when the response that supplied the values was newer.
export function observe(previous, helper, started) {
  const sameSeries = previous && previous.helper.series === helper.series;
  const repeat = sameSeries && previous.helper.timestamp === helper.timestamp;
  // A pending response may have been captured before the first successful poll.
  const newer = sameSeries && helper.timestamp > (previous.helper.timestamp ?? 0);
  const older = sameSeries && (helper.timestamp ?? 0) < previous.helper.timestamp;
  const superseded = !newer && previous?.order > started.order;
  if (older || (superseded && !repeat)) {
    return previous;
  }
  const ms = helper.state === "live" ? helper.fresh_ms ?? 0 : Infinity;
  return {
    helper: superseded ? previous.helper : helper,
    order: Math.max(started.order, previous?.order ?? 0),
    mono: Math.min(started.mono + ms, repeat ? previous.mono : Infinity),
    wall: Math.min(started.wall + ms, repeat ? previous.wall : Infinity),
  };
}

export function remainingMs(observation) {
  return Math.min(observation.mono - performance.now(), observation.wall - Date.now());
}
