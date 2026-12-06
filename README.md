# Zuno Connect AI

Zuno is an independent, student-focused AI learning companion, with a general assistant mode. It is aligned with the broad Smart Education direction of SIH 2025 problem statement **SIH25140 — Student Innovation**. Students can learn concepts step by step, practise topics, plan revision, and ask questions about supported notes and documents in English, Hindi, or Hinglish. The adaptive learning experience runs through Zuno's configured Groq API; Neon 1.5 is a response workflow, not a separately trained model.

See [`SIH25140_ALIGNMENT.md`](SIH25140_ALIGNMENT.md) for the scope, feature mapping, limitations, and references. This alignment does not mean Zuno was officially selected by SIH.

## Features
- AI research assistant
- FAQ database
- TF-IDF + cosine similarity question matching
- Confidence score
- Automatic enquiry tickets for low-confidence questions
- Chat history
- Admin login
- FAQ add/edit/delete
- Enquiry status and replies
- Basic analytics

## Run locally

```bash
python -m venv venv
```

Windows:
```bash
venv\Scripts\activate
```

Install the backend dependencies:
```bash
pip install -r requirements-backend.txt
```

For Supabase, run [`supabase_schema.sql`](supabase_schema.sql) in the Supabase SQL Editor, then configure the server-only `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` values in `.env`. The service-role key must never be placed in frontend code.

Scanned PDF and image OCR also requires the Tesseract OCR application installed on the server. The Python OCR packages are included in `requirements-backend.txt`.

Run:
```bash
python app.py
```

Open:
http://127.0.0.1:5000

## Admin access
Admin accounts are read from the Supabase `admins` table. Existing SQLite demo accounts are not copied automatically. Store a Werkzeug password hash in `password_hash` (or retain an existing hash in `password`) and change any demo credentials before public deployment.

## Deployment note
The current Flask routes use Supabase for persistent data. `zuno.db` and `database.py` remain in the repository for the legacy SQLite implementation; they are not the active store for the current routes.

See [`DEPLOYMENT.md`](DEPLOYMENT.md) for the Render setup and production requirements.

The deployable source and original folder structure are in `zuno-source.zip`.
The root Dockerfile extracts it during the Render build. Deployment secrets
belong in the hosting dashboard and must never be committed to this repository.
