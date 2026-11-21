"""Muestra los eventos de un slice tal como los registró el Platform Manager (solo lectura).

Uso en el app server:
  docker exec -i g5-app-platform-manager-1 python - fallidos      < ~/g5-app/scripts/eventos_slice.py
  docker exec -i g5-app-platform-manager-1 python - <slice_id>    < ~/g5-app/scripts/eventos_slice.py
"""
import sqlite3
import sys
import time

db = sqlite3.connect("/app/state/cluster.db")
arg = sys.argv[1] if len(sys.argv) > 1 else "fallidos"
if arg == "fallidos":
    slices = db.execute("SELECT id, name, status FROM slices WHERE status LIKE 'FAILED%' ORDER BY rowid").fetchall()
else:
    slices = db.execute("SELECT id, name, status FROM slices WHERE id=?", (arg,)).fetchall()
if not slices:
    print("No hay slices que coincidan")
for sid, name, status in slices:
    print("=" * 100)
    print("Slice %s  (%s)  estado final: %s" % (sid, name, status))
    print("=" * 100)
    for seq, ts, event, detail in db.execute(
            "SELECT seq, timestamp, event, detail FROM events WHERE slice_id=? ORDER BY seq", (sid,)):
        hora = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "--:--:--"
        print("%s  %-16s %s" % (hora, event, (detail or "")[:120]))
    reservas = db.execute("SELECT COUNT(*) FROM allocations WHERE slice_id=?", (sid,)).fetchone()[0]
    print("Reservas que siguen activas para este slice: %d" % reservas)
    print()
