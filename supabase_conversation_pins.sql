-- Apply once in the Supabase SQL Editor to enable persistent conversation pins.
alter table public.zuno_conversations
    add column if not exists is_pinned boolean not null default false;
