"""Read-only duplicate-key report. Never deletes alert/evidence/audit history."""
import json

from supplypulse.db import get_connection

with get_connection() as conn, conn.cursor() as cur:
    cur.execute("""SELECT entity_type,entity_id,coalesce(warehouse_id,''),as_of_date,
        array_agg(alert_id ORDER BY alert_id) FROM serving.alerts
        GROUP BY entity_type,entity_id,coalesce(warehouse_id,''),as_of_date HAVING count(*)>1""")
    duplicates = cur.fetchall()
    print(json.dumps({"duplicate_groups": len(duplicates), "groups": duplicates}, default=str, indent=2))
    raise SystemExit(1 if duplicates else 0)
