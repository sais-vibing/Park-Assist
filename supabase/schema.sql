-- =====================================================================
-- Park Assist: Supabase schema (Postgres + Realtime + Auth + Storage)
-- Idempotent: safe to paste into the Supabase SQL Editor and re-run.
--
-- Who can see what
--   anon (public customer site) : SELECT on facilities, slots, camera_heartbeats ONLY.
--                                 No plates, no sessions, no review items, no storage.
--   authenticated (operators)   : full access to every table and both buckets.
--
-- IMPORTANT: "authenticated = admin" means ANY signed-up user is an operator.
--   In Supabase -> Authentication -> Sign In / Providers, turn OFF "Allow new users to sign up"
--   and create operators by invitation only (Authentication -> Users -> Invite).
--
-- Times are stored as timestamptz (UTC). The admin UI shows them in Asia/Kolkata (IST).
-- =====================================================================

-- ---------- Tables ----------------------------------------------------

create table if not exists public.facilities (
  id           text primary key,
  name         text    not null,
  subtitle     text,
  city         text,
  total_slots  int     not null default 0 check (total_slots >= 0),
  is_active    boolean not null default true
);

create table if not exists public.slots (
  id           text primary key,                                   -- 'A1'..'A5', 'B1'..'B5'
  facility_id  text not null references public.facilities(id) on delete cascade,
  row_label    text not null check (row_label in ('A', 'B')),
  position     int  not null check (position between 1 and 50),
  status       text not null default 'unknown'
               check (status in ('available', 'occupied', 'unknown')),
  -- Normalized (0..1) quadrilateral in the slot-camera frame: [[x,y],[x,y],[x,y],[x,y]]
  polygon      jsonb,
  updated_at   timestamptz not null default now(),
  unique (facility_id, row_label, position)
);

create table if not exists public.camera_heartbeats (
  role          text primary key check (role in ('entrance', 'slots', 'exit')),
  facility_id   text not null references public.facilities(id) on delete cascade,
  source_type   text,          -- plain label only: 'phone', 'webcam', 'usb', 'rtsp'. NEVER a camera URL (anon can read this).
  last_seen_at  timestamptz,
  is_active     boolean not null default false
);

create table if not exists public.parking_sessions (
  id                uuid primary key default gen_random_uuid(),
  facility_id       text not null references public.facilities(id) on delete cascade,
  event_uuid        uuid not null unique,          -- idempotency key from the backend: a retry never creates a 2nd row
  plate_raw         text not null,                 -- exactly what OCR read, never edited
  plate_normalized  text not null,                 -- uppercase, no spaces/hyphens; O/0 and I/1 are never swapped
  entry_at          timestamptz not null,
  exit_at           timestamptz,
  duration_seconds  int check (duration_seconds is null or duration_seconds >= 0),
  status            text not null default 'active' check (status in ('active', 'closed')),
  check (exit_at is null or exit_at >= entry_at)   -- works across midnight; exit can never precede entry
);

-- One ACTIVE session per plate per facility (a duplicate entry goes to the Review Queue instead).
create unique index if not exists parking_sessions_one_active_per_plate
  on public.parking_sessions (facility_id, plate_normalized) where status = 'active';
create index if not exists parking_sessions_entry_at_idx on public.parking_sessions (entry_at desc);

create table if not exists public.review_items (
  id               uuid primary key default gen_random_uuid(),
  facility_id      text not null references public.facilities(id) on delete cascade,
  event_uuid       uuid not null unique,
  role             text check (role in ('entrance', 'slots', 'exit')),
  plate_raw        text,
  reason           text not null,            -- e.g. 'unreadable', 'invalid_plate', 'duplicate_entry', 'unmatched_exit', 'conflict'
  crop_url         text,                     -- storage PATH inside the private 'plate-crops' bucket (UI makes a signed URL)
  status           text not null default 'open' check (status in ('open', 'resolved')),
  resolution_note  text,
  created_at       timestamptz not null default now()
);
create index if not exists review_items_open_idx on public.review_items (status, created_at desc);

-- ---------- updated_at uses the SERVER clock, never the browser's ------

create or replace function public.touch_updated_at() returns trigger
language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists slots_touch_updated_at on public.slots;
create trigger slots_touch_updated_at
  before update on public.slots
  for each row execute function public.touch_updated_at();

-- Camera heartbeats are stamped by the database clock too, so a phone or laptop with a wrong
-- clock can never make a dead camera look alive (or a live one look stale).
create or replace function public.stamp_heartbeat() returns trigger
language plpgsql as $$
begin
  new.last_seen_at := now();
  return new;
end $$;

drop trigger if exists camera_heartbeats_stamp on public.camera_heartbeats;
create trigger camera_heartbeats_stamp
  before insert or update on public.camera_heartbeats
  for each row when (new.is_active)
  execute function public.stamp_heartbeat();

-- ---------- Seed: EPCET, 10 facing bays, 3 camera roles -----------------

insert into public.facilities (id, name, subtitle, city, total_slots, is_active)
values ('epcet', 'EPCET', 'East Point College of Engineering', 'Bengaluru', 10, true)
on conflict (id) do update
  set name = excluded.name, subtitle = excluded.subtitle, city = excluded.city,
      total_slots = excluded.total_slots, is_active = excluded.is_active;

-- Default polygons: a 2x5 facing grid (row A on the left half, row B on the right half of the frame).
-- Operators refine them in the admin "Slot Polygon Editor". Existing polygons are never overwritten.
insert into public.slots (id, facility_id, row_label, position, status, polygon)
select
  r.row_label || p.pos,
  'epcet',
  r.row_label,
  p.pos,
  'unknown',
  jsonb_build_array(
    jsonb_build_array(r.x0,  round(((p.pos - 1) * 0.18 + 0.05)::numeric, 3)),
    jsonb_build_array(r.x1,  round(((p.pos - 1) * 0.18 + 0.05)::numeric, 3)),
    jsonb_build_array(r.x1,  round(( p.pos      * 0.18 + 0.03)::numeric, 3)),
    jsonb_build_array(r.x0,  round(( p.pos      * 0.18 + 0.03)::numeric, 3))
  )
from (values ('A', 0.06, 0.42), ('B', 0.58, 0.94)) as r(row_label, x0, x1)
cross join generate_series(1, 5) as p(pos)
on conflict (id) do nothing;

insert into public.camera_heartbeats (role, facility_id, source_type, last_seen_at, is_active)
values ('entrance', 'epcet', null, null, false),
       ('slots',    'epcet', null, null, false),
       ('exit',     'epcet', null, null, false)
on conflict (role) do nothing;

-- ---------- Row Level Security ----------------------------------------

alter table public.facilities        enable row level security;
alter table public.slots             enable row level security;
alter table public.camera_heartbeats enable row level security;
alter table public.parking_sessions  enable row level security;
alter table public.review_items      enable row level security;

-- Public read (customer site): facilities, slots, camera heartbeats.
drop policy if exists "public read facilities" on public.facilities;
create policy "public read facilities" on public.facilities
  for select to anon, authenticated using (true);

drop policy if exists "public read slots" on public.slots;
create policy "public read slots" on public.slots
  for select to anon, authenticated using (true);

drop policy if exists "public read heartbeats" on public.camera_heartbeats;
create policy "public read heartbeats" on public.camera_heartbeats
  for select to anon, authenticated using (true);

-- Operators (authenticated): full access everywhere.
drop policy if exists "operators all facilities" on public.facilities;
create policy "operators all facilities" on public.facilities
  for all to authenticated using (true) with check (true);

drop policy if exists "operators all slots" on public.slots;
create policy "operators all slots" on public.slots
  for all to authenticated using (true) with check (true);

drop policy if exists "operators all heartbeats" on public.camera_heartbeats;
create policy "operators all heartbeats" on public.camera_heartbeats
  for all to authenticated using (true) with check (true);

drop policy if exists "operators all sessions" on public.parking_sessions;
create policy "operators all sessions" on public.parking_sessions
  for all to authenticated using (true) with check (true);

drop policy if exists "operators all reviews" on public.review_items;
create policy "operators all reviews" on public.review_items
  for all to authenticated using (true) with check (true);

-- Belt and braces: anon has no table privileges at all on plate data.
revoke all on public.parking_sessions from anon;
revoke all on public.review_items     from anon;
revoke insert, update, delete on public.facilities, public.slots, public.camera_heartbeats from anon;

-- ---------- Realtime --------------------------------------------------
-- RLS still applies to Realtime: anon only receives slots / camera_heartbeats changes.

do $$
declare t text;
begin
  foreach t in array array['slots', 'camera_heartbeats', 'parking_sessions', 'review_items'] loop
    if not exists (
      select 1 from pg_publication_tables
      where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = t
    ) then
      execute format('alter publication supabase_realtime add table public.%I', t);
    end if;
  end loop;
end $$;

-- ---------- Storage: two PRIVATE buckets --------------------------------
--   plate-crops : plate images attached to Review Queue items (path stored in review_items.crop_url).
--   live-frames : newest JPEG per camera role, overwritten in place (e.g. 'epcet/slots.jpg').
--                 The admin camera page upserts it about once a second; the Python backend (Step 3)
--                 downloads it with the service-role key. Nothing queues; only the latest frame exists.

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('plate-crops', 'plate-crops', false, 2097152, array['image/jpeg', 'image/png']),
       ('live-frames', 'live-frames', false, 2097152, array['image/jpeg'])
on conflict (id) do nothing;

drop policy if exists "operators read private buckets" on storage.objects;
create policy "operators read private buckets" on storage.objects
  for select to authenticated using (bucket_id in ('plate-crops', 'live-frames'));

drop policy if exists "operators insert private buckets" on storage.objects;
create policy "operators insert private buckets" on storage.objects
  for insert to authenticated with check (bucket_id in ('plate-crops', 'live-frames'));

drop policy if exists "operators update private buckets" on storage.objects;
create policy "operators update private buckets" on storage.objects
  for update to authenticated using (bucket_id in ('plate-crops', 'live-frames'))
  with check (bucket_id in ('plate-crops', 'live-frames'));

drop policy if exists "operators delete private buckets" on storage.objects;
create policy "operators delete private buckets" on storage.objects
  for delete to authenticated using (bucket_id in ('plate-crops', 'live-frames'));

-- No anon policy exists on storage.objects for these buckets, so the public cannot list or read them.
