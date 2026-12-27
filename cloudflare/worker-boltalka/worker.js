/**
 * Boltalka public relay (same mechanism as the cassette player).
 *
 * The player server runs at home and is exposed through a temporary HTTPS
 * tunnel (localhost.run / Cloudflare Quick Tunnel; serveo.net anonymous
 * tunnels now expire after 10 minutes). A free
 * tunnel gets a new hostname whenever it reconnects, so this Worker stores
 * the current origin in KV and is the stable public address for the web
 * player and the Android app.
 *
 * Routes:
 *   POST /__tunnel/register  { "url": "https://..." }  (Bearer REGISTER_TOKEN)
 *   GET  /__tunnel/status                             (no secrets)
 *   *                                                       proxy to origin
 */

const ORIGIN_KEY = 'boltalka-origin';

export default {
  // Keep-alive: every 10 minutes (cron in wrangler.toml) ping the current
  // origin so free hosts (Render/Fly) do not fall asleep. The watchdog on
  // the server side keeps the tunnel + origin itself alive.
  async scheduled(event, env, ctx) {
    ctx.waitUntil(pingOrigin(env));
  },

  async fetch(request, env) {
    try {
      return await handleRequest(request, env);
    } catch (error) {
      // Never leak a bare Cloudflare 502 / runtime error to the player.
      // Keep the real exception in Worker logs for diagnosis.
      console.error('Boltalka Worker error', error);
      return offlineReply(request, 'Технические шоколадки: сервер обновляется');
    }
  },
};

async function handleRequest(request, env) {
    const url = new URL(request.url);

    if (url.pathname === '/__tunnel/register') {
      return registerOrigin(request, env);
    }
    if (url.pathname === '/__tunnel/status') {
      return tunnelStatus(request, env);
    }
    if (url.pathname === '/__tunnel/ping') {
      const result = await pingOrigin(env);
      return json(result, result.ok ? 200 : 502);
    }

    const origin = await env.TUNNEL.get(ORIGIN_KEY);
    if (!origin) return offlineReply(request, 'Сервер ещё не подключён');

    let target;
    try {
      target = new URL(origin);
    } catch {
      return offlineReply(request, 'Адрес сервера задан неверно');
    }

    const upstreamUrl = target.origin + url.pathname + url.search;
    const headers = new Headers(request.headers);
    headers.delete('host');
    // Force identity so the Worker does not double-decompress static files.
    headers.set('accept-encoding', 'identity');
    headers.set('x-forwarded-host', url.host);
    headers.set('x-forwarded-proto', 'https');
    // Pinggy shows a browser interstitial warning page for browser
    // User-Agents; a non-browser UA goes straight to the tunnel.
    headers.set('user-agent', 'Boltalka-Relay/1.0');
    // The tunnel provider may replace X-Forwarded-Host with its own hostname.
    // This header keeps the stable public Worker address in /api/app/config.
    headers.set('x-casse-public-host', url.host);
    const clientIp = request.headers.get('cf-connecting-ip');
    if (clientIp) headers.set('x-forwarded-for', clientIp);

    const init = {
      method: request.method,
      headers,
      redirect: 'manual',
    };
    if (request.method !== 'GET' && request.method !== 'HEAD' && request.body) {
      init.body = request.body;
      init.duplex = 'half';
    }

    const canRetry = request.method === 'GET' || request.method === 'HEAD';

    // A free tunnel can briefly return its own HTML/empty 502/503/504 page,
    // or lose the home server. 530/1016 is Cloudflare's "origin DNS error"
    // page: the tunnel hostname no longer resolves. Treat all of these as
    // tunnel failures. Real messenger errors are JSON and pass through.
    const tunnelError = (response) => {
      const type = (response.headers.get('content-type') || '').toLowerCase();
      // 52x = Cloudflare could not reach the origin (dead tunnel hostnames
      // surface as 521/522/523/524/525/526/530 depending on the failure).
      return [502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 530].includes(response.status)
        && !type.includes('application/json');
    };

    // Two tunnel origins under the same public link: the primary
    // "boltalka-origin" and a backup "boltalka-origin2" from a second
    // provider (maintained by govorilka_watchdog.sh). A safe request whose
    // primary origin is dead falls through to the backup instead of
    // showing the offline page / a bare 530.
    const origins = [];
    const addOrigin = (value) => {
      try {
        const origin = new URL(value).origin;
        if (!origins.includes(origin)) origins.push(origin);
      } catch { /* ignore bad value */ }
    };
    addOrigin(target.origin);
    try { addOrigin(await env.TUNNEL.get(ORIGIN_KEY)); } catch { /* primary from target */ }
    try { addOrigin(await env.TUNNEL.get('boltalka-origin2')); } catch { /* no backup */ }

    let upstream = null;
    for (const origin of origins) {
      try {
        const res = await fetch(origin + url.pathname + url.search, init);
        if (!canRetry || !tunnelError(res)) { upstream = res; break; }
        upstream = res;
      } catch {
        if (!canRetry) return offlineReply(request, 'Технические шоколадки: сервер обновляется');
        // Safe request: fall through to the next origin.
      }
    }
    if (!upstream || tunnelError(upstream)) {
      return offlineReply(request, 'Технические шоколадки: сервер обновляется');
    }

    const responseHeaders = copyHeaders(upstream.headers);
    const location = responseHeaders.get('location');
    if (location) {
      try {
        const resolved = new URL(location, target.origin);
        if (resolved.origin === target.origin) {
          responseHeaders.set('location', resolved.pathname + resolved.search + resolved.hash);
        }
      } catch { /* keep the original location */ }
    }

    responseHeaders.set('strict-transport-security', 'max-age=31536000');
    responseHeaders.set('x-content-type-options', 'nosniff');
    responseHeaders.set('referrer-policy', 'same-origin');
    if (url.pathname.startsWith('/api/')) {
      responseHeaders.set('cache-control', 'no-store');
    }

    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders,
    });
}

async function registerOrigin(request, env) {
  if (request.method !== 'POST') {
    return json({ error: 'method_not_allowed' }, 405);
  }
  const expected = env.REGISTER_TOKEN || '';
  const provided = (request.headers.get('authorization') || '').replace(/^Bearer\s+/i, '');
  if (!expected || !timingSafeEqual(provided, expected)) {
    return json({ error: 'forbidden' }, 403);
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return json({ error: 'bad_json' }, 400);
  }

  const value = body && typeof body.url === 'string' ? body.url.trim().replace(/\/+$/, '') : '';
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    return json({ error: 'bad_url' }, 400);
  }
  if (parsed.protocol !== 'https:' || parsed.pathname !== '/' || parsed.search || parsed.hash) {
    return json({ error: 'bad_url' }, 400);
  }

  await env.TUNNEL.put(ORIGIN_KEY, parsed.origin);
  return json({ ok: true, origin: parsed.origin });
}

async function pingOrigin(env) {
  const origin = await env.TUNNEL.get(ORIGIN_KEY).catch(() => null);
  const backup = await env.TUNNEL.get('boltalka-origin2').catch(() => null);
  const tryPing = async (value) => {
    if (!value) return null;
    try {
      const res = await fetch(new URL(value).origin + '/?keepalive=' + Date.now(), {
        method: 'GET',
        redirect: 'manual',
      });
      return res.status;
    } catch {
      return 0;
    }
  };
  const primaryStatus = await tryPing(origin);
  if (primaryStatus && primaryStatus < 500) {
    return { ok: true, via: 'primary', status: primaryStatus, origin };
  }
  const backupStatus = await tryPing(backup);
  if (backupStatus && backupStatus < 500) {
    return { ok: true, via: 'backup', status: backupStatus, origin: backup };
  }
  return { ok: false, primaryStatus, backupStatus, origin, backup };
}

async function tunnelStatus(request, env) {
  const origin = await env.TUNNEL.get(ORIGIN_KEY);
  const expected = env.REGISTER_TOKEN || '';
  const provided = (request.headers.get('authorization') || '').replace(/^Bearer\s+/i, '');
  const detailed = Boolean(expected) && timingSafeEqual(provided, expected);
  return json({
    ok: true,
    online: Boolean(origin),
    ...(detailed ? { origin } : {}),
  });
}

function copyHeaders(source) {
  const result = new Headers();
  for (const [name, value] of source) {
    if (name.toLowerCase() !== 'set-cookie') result.set(name, value);
  }
  const cookies = typeof source.getSetCookie === 'function' ? source.getSetCookie() : [];
  for (const cookie of cookies) result.append('set-cookie', cookie);
  return result;
}

function offlineReply(request, message) {
  const wantsJson = request.url.includes('/api/') ||
    (request.headers.get('accept') || '').includes('application/json');
  if (wantsJson) {
    return json({ ok: false, error: 'online_offline', message }, 503);
  }
  const html = `<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Говорилка 2003 · Технические шоколадки</title>
<style>
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: #3a6ea5; font: 13px Tahoma, Verdana, sans-serif; color: #000;
    padding: 16px; box-sizing: border-box; }
  .win { width: min(520px, 100%); background: #ece9d8; border: 2px outset #f5f2e4;
    box-shadow: 4px 4px 0 rgba(0, 0, 0, 0.35); }
  .title { background: linear-gradient(90deg, #000080, #1084d0); color: #fff;
    font-weight: bold; padding: 5px 10px; }
  .body { padding: 18px 16px 14px; text-align: center; }
  h1 { font-size: 18px; margin: 0 0 10px; color: #7a0c12; }
  p { margin: 0 0 10px; line-height: 1.5; }
  .choc { display: inline-block; margin: 2px 0 12px; }
  .choc i { display: inline-block; width: 22px; height: 22px; background: #6b3a1f;
    border: 2px outset #a06a42; margin: 1px; }
  a { color: #000080; }
</style></head><body>
<main class="win">
  <div class="title">Говорилка 2003 — Технические шоколадки</div>
  <div class="body">
    <span class="choc"><i></i><i></i><i></i><i></i><i></i><i></i></span>
    <h1>Технические шоколадки на сервере</h1>
    <p>${escapeHtml(message)}.</p>
    <p>Мы обновляем Говорилку — совсем чуть-чуть. Загляни через минутку:
    страница сама оживёт, как только работы закончатся.</p>
    <p><a href="/">Попробовать снова</a></p>
  </div>
</main>
</body></html>`;
  return new Response(html, {
    status: 503,
    headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
  });
}

function json(value, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  });
}

function timingSafeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let result = 0;
  for (let i = 0; i < a.length; i += 1) result |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return result === 0;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));
}
