ZUNO SUPABASE BACKEND DATA LAYER — SAFE FIRST PATCH

Files:
- supabase_store.py: server-side data-access functions for FAQs, verified
  knowledge, chat history, enquiries, admin dashboard summaries, and admin
  lookup.
- test_supabase_backend.py: read-only test of the data-access layer.

Install/requirements:
- Requires the existing supabase_client.py from the previous connection ZIP.
- Requires supabase and python-dotenv packages already installed.
- Keep SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in the local .env only.

Important:
- This patch does NOT replace app.py or database.py.
- It does NOT delete or modify zuno.db.
- It does NOT yet switch the live Flask routes. That is intentional: first
  verify the data layer, then update the routes with the current app files.
- Do not expose the service-role/secret key in frontend code or commit .env.
