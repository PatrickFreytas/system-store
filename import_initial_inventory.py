#!/usr/bin/env python3
"""
Carga inicial del inventario desde el Excel de IMG (WMS v3).

Uso (con el sistema detenido):
    .venv\\Scripts\\python.exe import_initial_inventory.py "Inventario CUT OUTS y CUCHILLAS actualizado.xlsx"

- Hace un respaldo de la base antes de importar.
- Asigna cada articulo a una de las 7 familias del WMS.
- La mercaderia importada queda PENDIENTE DE UBICAR (se asigna en "Ubicar pendientes").
- No sobrescribe articulos que ya tienen movimientos.
"""
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime

from openpyxl import load_workbook

import app as wms

if len(sys.argv) < 2:
    raise SystemExit('Uso: python import_initial_inventory.py "Inventario.xlsx"')
xlsx = sys.argv[1]
wms.init_db()
backup = wms.backup_db("pre_importacion")
print(f"Respaldo previo: {backup}")

wb = load_workbook(xlsx, data_only=True)
con = sqlite3.connect(wms.DB)
con.row_factory = sqlite3.Row
con.execute("PRAGMA foreign_keys=ON")
now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def clean(v):
    return "" if v is None else str(v).strip()


products, serial_rows = {}, []
# Hoja DETALLE: una fila por unidad (Cut Outs / Seccionadores) -> familia Seccionadores
if "DETALLE" in wb.sheetnames:
    ws = wb["DETALLE"]
    headers = [clean(x) for x in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
    for vals in ws.iter_rows(min_row=2, values_only=True):
        row = dict(zip(headers, vals))
        code = clean(row.get("Código"))
        if not code:
            continue
        desc = clean(row.get("Descripción")) or code
        rec = products.setdefault(code, {"description": desc, "brand": clean(row.get("Marca")),
                                         "model": clean(row.get("Modelo")), "category": "Seccionadores", "qty": 0})
        rec["qty"] += 1
        serial_rows.append((code, clean(row.get("N° Serie")), clean(row.get("Estado")), clean(row.get("Observaciones"))))

# Hojas resumen. Los reclosers (reconectadores) se clasifican como Interruptores.
for sheet, family in [("Pararrayos", "Pararrayos"), ("Transformadores", "Transformadores"), ("Reclosers", "Interruptores")]:
    if sheet not in wb.sheetnames:
        continue
    ws = wb[sheet]
    hdr = None
    for ridx in range(1, min(ws.max_row, 20) + 1):
        vals = [clean(v) for v in next(ws.iter_rows(min_row=ridx, max_row=ridx, values_only=True))]
        if "Código" in vals and "Cantidad" in vals:
            hdr, headers = ridx, vals
            break
    if not hdr:
        continue
    for vals in ws.iter_rows(min_row=hdr + 1, values_only=True):
        row = dict(zip(headers, vals))
        code = clean(row.get("Código"))
        if not code:
            continue
        try:
            qty = float(row.get("Cantidad") or 0)
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            continue
        desc = clean(row.get("Descripción")) or f"{family} · {clean(row.get('Modelo')) or 'descripción pendiente'}"
        products[code] = {"description": desc, "brand": clean(row.get("Marca")), "model": clean(row.get("Modelo")),
                          "category": family, "qty": qty}

dups = {s for s, n in Counter(s for _, s, _, _ in serial_rows if s).items() if n > 1}
created = updated = skipped = 0
for code, r in products.items():
    old = con.execute("SELECT id FROM products WHERE code=?", (code,)).fetchone()
    if old:
        if con.execute("SELECT COUNT(*) n FROM movements WHERE product_id=?", (old["id"],)).fetchone()["n"]:
            skipped += 1
            continue
        pid = old["id"]
        con.execute("""UPDATE products SET description=?,brand=?,model=?,category=?,unit='UND',stock=?,updated_at=? WHERE id=?""",
                    (r["description"], r["brand"], r["model"], r["category"], r["qty"], now, pid))
        updated += 1
    else:
        pid = con.execute("""INSERT INTO products(code,description,brand,model,unit,category,min_stock,max_stock,
                             unit_cost,stock,active,created_at,updated_at) VALUES(?,?,?,?,'UND',?,0,0,0,?,1,?,?)""",
                          (code, r["description"], r["brand"], r["model"], r["category"], r["qty"], now, now)).lastrowid
        created += 1
    con.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,responsible,notes,user,stock_before,stock_after)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (now, "ENTRADA", pid, r["qty"], "STOCK-INICIAL-EXCEL", "Importación WMS",
                 "Carga inicial desde Excel; mercadería pendiente de ubicar", "importador", 0, r["qty"]))

serials = 0
for code, serial, estado, notes in serial_rows:
    prow = con.execute("SELECT id FROM products WHERE code=?", (code,)).fetchone()
    if not prow or not serial:
        continue
    flag = "DUPLICADA EN EXCEL" if serial in dups else "Importada desde Excel"
    con.execute("""INSERT INTO serials(product_id,serial,status,source,notes,created_at)
                   VALUES(?,?,'DISPONIBLE','REAL',?,?)""",
                (prow["id"], serial, f"{flag}; estado Excel: {estado or '—'}; {notes}".strip("; "), now))
    serials += 1

con.execute("""INSERT INTO audit_log(ts,username,full_name,role,action,module,ref,detail,ip)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (now, "importador", "Importación desde Excel", "ADMIN", "IMPORTAR", "Carga inicial", os.path.basename(xlsx),
             f"{created} artículos nuevos, {updated} actualizados, {skipped} omitidos por tener movimientos, {serials} series", "local"))
con.commit()
con.close()
report = {"archivo": os.path.basename(xlsx), "articulos_leidos": len(products), "nuevos": created,
          "actualizados": updated, "omitidos_con_movimientos": skipped, "series_importadas": serials,
          "series_duplicadas": sorted(dups), "registros_sin_serie": sum(1 for _, s, _, _ in serial_rows if not s),
          "respaldo_previo": backup,
          "siguiente_paso": "Asigna en cada ficha la ubicación fija del layout, mínimo, máximo y costo; luego ubica la mercadería en «Ubicar pendientes»."}
with open(os.path.join(wms.APP_DIR, "reporte_importacion_inventario.json"), "w", encoding="utf-8") as fh:
    json.dump(report, fh, ensure_ascii=False, indent=2)
print(json.dumps(report, ensure_ascii=False, indent=2))
