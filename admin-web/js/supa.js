// Supabase connection for the operator site.
// Config comes from /api/config (Vercel env vars: SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY).
// Without config we return null. A local UI preview (sample data, nothing saved) is allowed
// ONLY on localhost, so a misconfigured public deployment can never look like a working admin.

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
    return window.supabase.createClient(cfg.SUPABASE_URL, cfg.SUPABASE_PUBLISHABLE_KEY, {
      auth: { persistSession: true, autoRefreshToken: true },
    });
  } catch {
    return null;
  }
}

export const isLocalhost = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
export const PREVIEW_KEY = 'pa-local-preview';
export const previewAllowed = () => isLocalhost && sessionStorage.getItem(PREVIEW_KEY) === '1';

// A camera silent for more than 10 s is offline; customers then see every bay as Unknown.
export const STALE_MS = 10_000;
export function isFresh(hb, now = Date.now()) {
  if (!hb || !hb.is_active || !hb.last_seen_at) return false;
  return now - Date.parse(hb.last_seen_at) <= STALE_MS;
}
