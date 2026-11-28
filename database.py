import sqlite3
from pathlib import Path
from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "zuno.db"


def get_connection():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def add_column_if_missing(conn, table, column, definition):
    """Safely add a column to an existing database."""
    columns = [
        row["name"]
        for row in conn.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    ]

    if column not in columns:
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


def init_database():

    conn = get_connection()

    conn.executescript("""

    -- Frequently asked questions
    CREATE TABLE IF NOT EXISTS faqs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question TEXT NOT NULL,
        answer TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'General'
    );


    -- Chat conversation history
    CREATE TABLE IF NOT EXISTS chat_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_question TEXT NOT NULL,
        chatbot_answer TEXT,
        confidence_score REAL,
        category TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );


    -- User enquiries
    CREATE TABLE IF NOT EXISTS enquiries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question TEXT NOT NULL,
        category TEXT,
        status TEXT NOT NULL DEFAULT 'Pending',
        admin_reply TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );


    -- Admin accounts
    CREATE TABLE IF NOT EXISTS admins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL
    );


    -- General verified knowledge
    CREATE TABLE IF NOT EXISTS knowledge_base (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'General',
        source_name TEXT,
        source_url TEXT,
        verified_at TIMESTAMP,
        is_verified INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );


    -- Zuno user accounts
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT,
        google_sub TEXT UNIQUE,
        email_verified INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_login TIMESTAMP
    );

    -- Email verification codes (store only hashed OTPs)
    CREATE TABLE IF NOT EXISTS email_otps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL COLLATE NOCASE,
        otp_hash TEXT NOT NULL,
        purpose TEXT NOT NULL DEFAULT 'register',
        expires_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    -- Persistent, user-owned conversations
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL DEFAULT 'New conversation',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('user','assistant')),
        content TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    );

    -- User feedback
    CREATE TABLE IF NOT EXISTS feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        rating INTEGER NOT NULL,
        comment TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    """)


    # Safe migrations for databases created by earlier Zuno versions.
    # Existing records are preserved; legacy knowledge is not assumed verified.
    add_column_if_missing(conn, "knowledge_base", "is_verified", "INTEGER NOT NULL DEFAULT 0")
    # Preserve legacy records that already have both a verification timestamp and source URL.
    conn.execute("UPDATE knowledge_base SET is_verified=1 WHERE is_verified=0 AND verified_at IS NOT NULL AND source_url IS NOT NULL AND TRIM(source_url) != ''")

    # Migrate existing chat_history table.
    # Existing conversations will not be deleted.
    add_column_if_missing(
        conn,
        "chat_history",
        "session_id",
        "TEXT"
    )


    # Create indexes for faster searches.
    conn.executescript("""

    CREATE INDEX IF NOT EXISTS idx_faq_category
    ON faqs(category);

    CREATE INDEX IF NOT EXISTS idx_knowledge_category
    ON knowledge_base(category);

    CREATE INDEX IF NOT EXISTS idx_knowledge_verified
    ON knowledge_base(is_verified, verified_at);

    DROP INDEX IF EXISTS idx_knowledge_college;

    CREATE INDEX IF NOT EXISTS idx_chat_session
    ON chat_history(session_id);

    CREATE INDEX IF NOT EXISTS idx_enquiry_status
    ON enquiries(status);

    """)


    # Create the starter admin only if it doesn't exist.
    existing_admin = conn.execute(
        "SELECT id FROM admins WHERE username='admin'"
    ).fetchone()

    if not existing_admin:

        conn.execute(
            """
            INSERT INTO admins (username, password)
            VALUES (?, ?)
            """,
            (
                "admin",
                generate_password_hash("admin123")
            )
        )


    conn.executescript("""
    CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
    CREATE INDEX IF NOT EXISTS idx_otps_email ON email_otps(email, created_at);
    CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, updated_at);
    CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
    """)

    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_database()
    print("Zuno database initialized successfully.")
