#!/usr/bin/env bash
# Closes hung Chrome tabs in the shared `browser` container and alerts Telegram through Hermes. Runs as ubuntu (docker group)
# from browser-watchdog.timer every 10 minutes.
# Why: playwright-mcp attaches to every open tab on connect; one tab whose renderer never answers (typically after Chrome
# hit the container's memory cap) makes every Playwright call fail with "initializeServer: Timeout 30000ms exceeded" while
# Chrome itself looks healthy. Target.closeTarget is handled by the browser process, so it works on a hung renderer.
# Closes only after two failed probes (BROWSER_WATCHDOG_WAIT seconds apart) so a tab that is merely busy survives.
# BROWSER_WATCHDOG_DRY=1 reports hung tabs without closing or alerting.
set -euo pipefail

cdp=${BROWSER_WATCHDOG_CDP:-http://172.30.50.10:9223}
wait=${BROWSER_WATCHDOG_WAIT:-8}
profile=${HERMES_PROFILE:-orchestrator}
target=${HERMES_TARGET:-telegram}
container=${HERMES_CONTAINER:-hermes-gateway}
dry=${BROWSER_WATCHDOG_DRY:-}

# ponytail: the probe runs as node inside playwright-mcp (the only container on browser-net with node); the browser image has no
# node and CDP must not be published. Each probe waits at most 8s, so one run is bounded by tabs x ~2 x 8s plus WAIT.
probe=$(cat <<'JS'
(async () => {
  const [cdp, wait, dry] = [process.env.CDP, +process.env.WAIT * 1000, !!process.env.DRY];
  const v = await (await fetch(cdp + '/json/version', { signal: AbortSignal.timeout(5000) })).json();
  const ws = new WebSocket(v.webSocketDebuggerUrl.replace(/^ws:\/\/[^/]+/, cdp.replace(/^http/, 'ws')));
  await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = () => no(new Error('websocket failed')); });
  let id = 0; const pending = {};
  ws.onmessage = e => { const d = JSON.parse(e.data); pending[d.id]?.(d); };
  const send = (method, params = {}, sessionId) => new Promise(ok => {
    const i = ++id; pending[i] = ok; ws.send(JSON.stringify({ id: i, method, params, sessionId }));
    setTimeout(() => ok(null), 8000);
  });
  const hung = async t => { // true when the page never answers a trivial command
    const a = await send('Target.attachToTarget', { targetId: t.targetId, flatten: true });
    if (!a?.result) return true;
    const r = await send('Runtime.evaluate', { expression: '1' }, a.result.sessionId);
    await send('Target.detachFromTarget', { sessionId: a.result.sessionId });
    return r === null;
  };
  const pages = async () => (await send('Target.getTargets')).result.targetInfos.filter(t => t.type === 'page');
  const first = [];
  for (const t of await pages()) if (await hung(t)) first.push(t);
  if (first.length) await new Promise(ok => setTimeout(ok, wait));
  for (const t of first) {
    if (!(await hung(t))) continue;
    if (!dry) await send('Target.closeTarget', { targetId: t.targetId });
    console.log((dry ? 'HUNG ' : 'CLOSED ') + t.url.slice(0, 120));
  }
  process.exit(0);
})().catch(e => { console.error('probe failed: ' + e.message); process.exit(2); });
JS
)

closed=$(printf '%s\n' "$probe" | docker exec -i -e CDP="$cdp" -e WAIT="$wait" -e DRY="$dry" playwright-mcp node -)
[ -n "$closed" ] || { echo "no hung tabs"; exit 0; }
echo "$closed"
[ -z "$dry" ] || exit 0

host=$(hostname)
msg=$(printf 'Chrome tab(s) stopped answering and were closed so Playwright MCP can attach again:\n\n```\n%s\n```\nCause: a hung renderer blocks every Playwright call with "initializeServer: Timeout 30000ms exceeded". Reopen the page if you still need it.' "$closed" | head -c 3800)
# ponytail: 60s cap; the tab is already closed, so a failed send only loses the alert (the next run finds nothing hung).
printf '%s\n' "$msg" | timeout 60 docker exec -i -u hermes "$container" hermes -p "$profile" send --to "$target" -s "🧹 Hung browser tab closed · $host" -f - >/dev/null
