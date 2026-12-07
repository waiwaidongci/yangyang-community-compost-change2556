from psycopg.types.json import Jsonb


def record(conn, actor_id, action, resource, details):
    conn.execute(
        "INSERT INTO audit_events(actor_id, action, resource, details) VALUES (%s,%s,%s,%s)",
        (actor_id, action, str(resource), Jsonb(details)),
    )


def recent(conn, size):
    return conn.execute(
        """SELECT a.id, a.action, a.resource, a.details, a.created_at, u.username AS actor
        FROM audit_events a LEFT JOIN users u ON u.id=a.actor_id
        ORDER BY a.id DESC LIMIT %s""", (size,),
    ).fetchall()
