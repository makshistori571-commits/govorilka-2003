#!/usr/bin/env python3
"""Cleanup test data from a Govorilka DB copy.

Keeps real users and the 4 seeded publics; deletes test users (retro*/load*
and other regression accounts), their content via FK cascades, test publics,
test guestbook entries, and orphan chats. Usage: cleanup_db.py <db-path>
"""
import sqlite3
import sys

KEEP_USERS = ("admin1", "poma1", "lordixa", "salto", "89069400910", "watchbot")
KEEP_PUBLIC_SLUGS = ("anonimnye-memy", "kassetnyy-sklad", "chernyy-rynok", "kino-2003", "moy-pablik")
DROP_GUESTBOOK_NAMES = ("Регрессия", "АноНиМуС")


def counts(c):
    out = {}
    for t in ("users", "publics", "guestbook", "chats", "messages",
              "wall_posts", "feed_posts", "files"):
        out[t] = c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    return out


def main():
    path = sys.argv[1]
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = ON")
    print("BEFORE:", counts(c))

    placeholders = ",".join("?" * len(KEEP_USERS))
    c.execute("BEGIN")
    cur = c.execute(f"DELETE FROM users WHERE username NOT IN ({placeholders})", KEEP_USERS)
    print("deleted users:", cur.rowcount)

    # Files whose owner was a deleted test account (owner_id set to NULL).
    cur = c.execute("DELETE FROM files WHERE owner_id IS NULL")
    print("deleted orphan files:", cur.rowcount)

    slugs = ",".join("?" * len(KEEP_PUBLIC_SLUGS))
    cur = c.execute(f"DELETE FROM publics WHERE slug NOT IN ({slugs})", KEEP_PUBLIC_SLUGS)
    print("deleted publics:", cur.rowcount)

    names = ",".join("?" * len(DROP_GUESTBOOK_NAMES))
    cur = c.execute(f"DELETE FROM guestbook WHERE name IN ({names})", DROP_GUESTBOOK_NAMES)
    print("deleted guestbook:", cur.rowcount)

    # Orphan rooms (no members left) and DMs with fewer than 2 members.
    cur = c.execute(
        """DELETE FROM chats WHERE id <> 1 AND (
             (kind = 'room' AND NOT EXISTS (SELECT 1 FROM chat_members cm WHERE cm.chat_id = chats.id))
             OR (kind = 'dm' AND (SELECT count(*) FROM chat_members cm WHERE cm.chat_id = chats.id) < 2)
           )"""
    )
    print("deleted chats:", cur.rowcount)
    c.commit()

    c.execute("VACUUM")
    print("AFTER:", counts(c))
    print("users left:", [r[0] for r in c.execute("SELECT username FROM users ORDER BY username")])
    print("publics left:", [r[0] for r in c.execute("SELECT slug FROM publics ORDER BY id")])
    print("guestbook left:", [r[0] for r in c.execute("SELECT name FROM guestbook ORDER BY id")])
    print("chats left:", [(r[0], r[1]) for r in c.execute("SELECT id, code FROM chats ORDER BY id")])
    bad = c.execute("PRAGMA foreign_key_check").fetchall()
    print("fk violations:", len(bad))
    c.close()


if __name__ == "__main__":
    main()
