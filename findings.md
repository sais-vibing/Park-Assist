# Findings

## Brand (from `docs/brand_kit`)
- Palette: background `#000000` (60%), text `#FFEC00` (25%), logo `#FFF200` (10%). No accent colours.
- Contrast yellow on black 17.3:1 (AAA). Bay states therefore use shape/text, not extra colours: solid = free, hatched = taken, dashed = unknown.
- Font: the brand book PDF is image-only and names no typeface, so pages use the system sans stack.
- Logo SVGs `horizontal-color` / `icon-color` carry a `#FFEC00` background, so they sit on a yellow top bar (matching colour).

## Technical
- Windows needs `tzdata` for `ZoneInfo("Asia/Kolkata")`; IST has no DST so a fixed +05:30 offset is used instead.
- Starlette 1.x `TestClient` warns that it prefers `httpx2`; we keep `httpx` and filter that single warning in `pyproject.toml`.
- Phones only allow `getUserMedia` on HTTPS (or localhost), hence the self-signed cert and the :8443 server.
- The HTTPS server runs in a helper thread with `lifespan="off"`: both servers share one `app`, so the frame buffer is shared and startup runs once.
- Home directory `C:\Users\<user>` is itself a git repo on the dev machine; always use `git -C C:\dev\Park-Assist ...`.
