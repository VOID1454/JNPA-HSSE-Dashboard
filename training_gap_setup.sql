-- Run once in Supabase SQL Editor, after existing staff_profiles table is installed.
-- This script only creates the verified manpower master.
-- It does NOT change training attendance or existing compliance targets.
create table if not exists public.organisation_manpower (
  organisation text primary key,
  manpower integer not null check (manpower >= 0),
  updated_by uuid references auth.users(id),
  updated_at timestamptz not null default now()
);

alter table public.organisation_manpower enable row level security;

drop policy if exists "approved staff read manpower" on public.organisation_manpower;
create policy "approved staff read manpower"
on public.organisation_manpower for select to authenticated
using (
 exists (
  select 1 from public.staff_profiles p
  where p.user_id = auth.uid() and p.active = true
 )
);

drop policy if exists "admin insert manpower" on public.organisation_manpower;
create policy "admin insert manpower"
on public.organisation_manpower for insert to authenticated
with check (
 updated_by = auth.uid() and exists (
  select 1 from public.staff_profiles p
  where p.user_id = auth.uid() and p.active = true and p.role = 'admin'
 )
);

drop policy if exists "admin update manpower" on public.organisation_manpower;
create policy "admin update manpower"
on public.organisation_manpower for update to authenticated
using (
 exists (
  select 1 from public.staff_profiles p
  where p.user_id = auth.uid() and p.active = true and p.role = 'admin'
 )
)
with check (
 updated_by = auth.uid() and exists (
  select 1 from public.staff_profiles p
  where p.user_id = auth.uid() and p.active = true and p.role = 'admin'
 )
);

create or replace function public.set_organisation_manpower_updated_at()
returns trigger language plpgsql as $$
begin
 new.updated_at = now();
 return new;
end;
$$;

drop trigger if exists organisation_manpower_updated_at on public.organisation_manpower;
create trigger organisation_manpower_updated_at
before update on public.organisation_manpower
for each row execute function public.set_organisation_manpower_updated_at();

-- IMPORTANT: Existing public.compliance_targets (organisation,course,
-- required_participants) must also be installed and populated with verified
-- official targets for pending-training figures to become available.
-- Do not generate targets from raw attendance totals.
