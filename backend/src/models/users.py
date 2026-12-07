from uuid import uuid4


def by_username(conn, username):
    return conn.execute(
        "SELECT id, username, role, password_hash FROM users WHERE username=%s AND active",
        (username,),
    ).fetchone()


def by_id(conn, user_id):
    return conn.execute(
        "SELECT id, username, role FROM users WHERE id=%s AND active", (user_id,),
    ).fetchone()


def insert(conn, username, role, digest):
    conn.execute(
        "INSERT INTO users(id, username, role, password_hash) VALUES (%s,%s,%s,%s) "
        "ON CONFLICT(username) DO NOTHING",
        (uuid4(), username, role, digest),
    )
