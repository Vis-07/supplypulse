"""Operator-only first administrator bootstrap; no seeded production password."""
import argparse
import getpass

from supplypulse.config import validate_security
from supplypulse.db import get_connection
from supplypulse.users_db import hash_password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    validate_security()
    password = getpass.getpass("New administrator password (minimum 16 characters): ")
    if len(password) < 16 or password != getpass.getpass("Confirm password: "):
        raise SystemExit("Password length or confirmation failed; nothing changed.")
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("LOCK TABLE dwh.users IN EXCLUSIVE MODE")
            cur.execute("SELECT count(*) FROM dwh.users WHERE role='admin' AND status='active'")
            if cur.fetchone()[0]:
                raise SystemExit("An active administrator exists; use the normal access workflow.")
            cur.execute("""INSERT INTO dwh.users(username,work_email,full_name,role,status,password_hash)
                VALUES (%s,%s,%s,'admin','active',%s)""",
                        (args.email.strip().lower(), args.email.strip().lower(), args.name, hash_password(password)))
        conn.commit()
        print("Initial administrator created. No password was written to logs.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
