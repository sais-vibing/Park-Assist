// Connects to Supabase using the PUBLIC config served by /api/config (Vercel env vars).
// If the config is missing (local static preview, or env vars not set yet) we return null
// and the page runs in clearly-labelled preview mode instead of throwing.

const SUPABASE_CDN = 'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2';

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = src;
    s.onload = resolve;
    s.onerror = reject;
    document.head.appendChild(s);
  });
}

// A phone on a weak network often loses the first request; without another try the page would stay disconnected.
async function withRetry(task) {
  for (const wait of [500, 2000]) {
    try { return await task(); } catch { await new Promise((r) => setTimeout(r, wait)); }
  }
  return task();
}

export async function connect() {
  if (location.protocol === 'file:') return null;
  try {
    const res = await withRetry(() => fetch('/api/config', { cache: 'no-store' }));
    if (!res.ok || !(res.headers.get('content-type') || '').includes('json')) return null;
    const cfg = await res.json();
    if (!cfg.SUPABASE_URL || !cfg.SUPABASE_PUBLISHABLE_KEY) return null;
    await withRetry(() => loadScript(SUPABASE_CDN));
    return window.supabase.createClient(cfg.SUPABASE_URL, cfg.SUPABASE_PUBLISHABLE_KEY);
  } catch {
    return null;
  }
}

// Sample data is only ever shown on localhost. A public deployment without config shows Unknown, never invented bays.
export const isLocalhost = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);

// A camera that has not checked in for more than 10 s is treated as offline:
// every bay then reads "unknown". We never show a stale "available".
export const STALE_MS = 10_000;

export function isFresh(heartbeat, now = Date.now()) {
  if (!heartbeat || !heartbeat.is_active || !heartbeat.last_seen_at) return false;
  return now - Date.parse(heartbeat.last_seen_at) <= STALE_MS;
}
