-- SRM TRP ANPR - Supabase (free tier) setup. Run once in: Dashboard > SQL Editor.

create table if not exists public.events (
  uuid         uuid primary key,
  plate        text        not null,
  plate_raw    text        not null default '',
  direction    text        not null check (direction in ('IN','OUT')),
  camera_id    text        not null,
  camera_name  text        not null default '',
  detected_at  timestamptz not null,
  confidence   real        not null default 0,
  status       text        not null default 'confirmed',
  corrected    boolean     not null default false,
  crop_name    text,
  device       text        not null default '',
  app_version  text        not null default '',
  synced_at    timestamptz not null default now()
);
create index if not exists events_detected_at_idx on public.events (detected_at desc);
create index if not exists events_plate_idx on public.events (plate);

-- The desktop app writes with the service key (bypasses RLS, never leaves the gate PC).
-- The web dashboard signs in with a Supabase Auth user and may only READ.
alter table public.events enable row level security;
drop policy if exists "signed-in users can read events" on public.events;
create policy "signed-in users can read events" on public.events
  for select to authenticated using (true);

-- Private bucket for plate crops; signed-in users may read them.
insert into storage.buckets (id, name, public) values ('plate-crops', 'plate-crops', false)
  on conflict (id) do nothing;
drop policy if exists "signed-in users can read crops" on storage.objects;
create policy "signed-in users can read crops" on storage.objects
  for select to authenticated using (bucket_id = 'plate-crops');

-- Live updates for the web dashboard.
do $$ begin
  alter publication supabase_realtime add table public.events;
exception when duplicate_object then null;
end $$;
