#!/usr/bin/env python3
"""Carga inventario inicial desde el Excel de IMG. Ejecutar con la BD detenida."""
import sqlite3, sys, os, re, json
from datetime import datetime
from collections import Counter
from openpyxl import load_workbook

DB=os.path.join(os.path.dirname(os.path.abspath(__file__)), "wms_img.db")
if len(sys.argv)<2:
    raise SystemExit('Uso: python import_initial_inventory.py "Inventario.xlsx"')
xlsx=sys.argv[1]
wb=load_workbook(xlsx,data_only=True)
con=sqlite3.connect(DB); con.row_factory=sqlite3.Row
con.execute("PRAGMA foreign_keys=ON")
# Requiere que app.py haya inicializado el esquema WMS v2
for table in ("stock_locations","serials"):
    con.execute(f"SELECT 1 FROM {table} LIMIT 1")
loc_map={}
for code,desc in [("DEMO-A01","DEMO · Cut Outs"),("DEMO-A02","DEMO · Seccionadores"),("DEMO-B01","DEMO · Pararrayos"),("DEMO-C01","DEMO · Transformadores"),("DEMO-D01","DEMO · Reclosers")]:
    con.execute("INSERT OR IGNORE INTO locations(code,description) VALUES(?,?)",(code,desc))
    loc_map[code]=con.execute("SELECT id FROM locations WHERE code=?",(code,)).fetchone()[0]
def clean(v): return "" if v is None else str(v).strip()
products={}
serial_rows=[]
# Detalle unitario Cut Outs / Seccionadores: stock = número de filas por código.
ws=wb["DETALLE"]
headers=[clean(x) for x in next(ws.iter_rows(min_row=1,max_row=1,values_only=True))]
for vals in ws.iter_rows(min_row=2,values_only=True):
    row=dict(zip(headers,vals)); code=clean(row.get("Código"))
    if not code: continue
    desc=clean(row.get("Descripción")) or code
    family="Seccionadores" if "seccion" in desc.lower() else "Cut Outs"
    rec=products.setdefault(code,{"description":desc,"brand":clean(row.get("Marca")),"model":clean(row.get("Modelo")),"category":family,"qty":0,"loc":"DEMO-A02" if family=="Seccionadores" else "DEMO-A01"})
    rec["qty"]+=1
    serial=clean(row.get("N° Serie"))
    serial_rows.append((code,serial,clean(row.get("Estado")) or "SIN ESTADO",clean(row.get("Observaciones"))))
# Hojas de resumen con cantidades agregadas por código.
for sheet,family,loc in [("Pararrayos","Pararrayos","DEMO-B01"),("Transformadores","Transformadores","DEMO-C01"),("Reclosers","Reclosers","DEMO-D01")]:
    ws=wb[sheet]
    hdrrow=None
    for ridx in range(1,min(ws.max_row,20)+1):
        vals=[clean(v) for v in next(ws.iter_rows(min_row=ridx,max_row=ridx,values_only=True))]
        if "Código" in vals and "Cantidad" in vals: hdrrow=ridx; headers=vals; break
    if not hdrrow: continue
    for vals in ws.iter_rows(min_row=hdrrow+1,values_only=True):
        row=dict(zip(headers,vals)); code=clean(row.get("Código"))
        if not code: continue
        try: qty=float(row.get("Cantidad") or 0)
        except (TypeError,ValueError): qty=0
        if qty<=0: continue
        desc=clean(row.get("Descripción")) or f"{family} · {clean(row.get('Modelo')) or 'Descripción pendiente'}"
        products[code]={"description":desc,"brand":clean(row.get("Marca")),"model":clean(row.get("Modelo")),"category":family,"qty":qty,"loc":loc}
# Identificar duplicados de serie en el archivo, sin descartar registros.
serial_counts=Counter(s for _,s,_,_ in serial_rows if s)
duplicates={s for s,n in serial_counts.items() if n>1}
created=updated=0
for code,r in products.items():
    locid=loc_map[r["loc"]]
    old=con.execute("SELECT id FROM products WHERE code=?",(code,)).fetchone()
    if old:
        pid=old["id"]
        # El importador no sobrescribe una importación previa ni movimientos existentes.
        existing=con.execute("SELECT COUNT(*) n FROM movements WHERE product_id=?",(pid,)).fetchone()["n"]
        if existing:
            continue
        con.execute("""UPDATE products SET description=?,brand=?,model=?,category=?,unit='UND',stock=?,location_id=? WHERE id=?""",
                    (r["description"],r["brand"],r["model"],r["category"],r["qty"],locid,pid)); updated+=1
    else:
        cur=con.execute("""INSERT INTO products(code,description,brand,model,unit,category,min_stock,location_id,stock)
                           VALUES(?,?,?,?,? ,?,0,?,?)""",(code,r["description"],r["brand"],r["model"],"UND",r["category"],locid,r["qty"]))
        pid=cur.lastrowid; created+=1
    con.execute("INSERT OR REPLACE INTO stock_locations(product_id,location_id,qty,source) VALUES(?,?,?,'REAL')",(pid,locid,r["qty"]))
    con.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,responsible,notes,user,stock_before,stock_after)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",(datetime.now().strftime("%Y-%m-%d %H:%M"),"ENTRADA",pid,r["qty"],"STOCK-INICIAL-EXCEL","Importación WMS","Carga inicial desde Excel; no representa movimiento físico nuevo","admin",0,r["qty"]))
# Series: preservar las vacías como incidencia en reporte, no insertar valores ficticios.
serial_inserted=0
for code,serial,status,notes in serial_rows:
    pidrow=con.execute("SELECT id FROM products WHERE code=?",(code,)).fetchone()
    if not pidrow: continue
    if serial:
        flag="DUPLICADA EN EXCEL" if serial in duplicates else "Importada desde Excel"
        con.execute("INSERT INTO serials(product_id,serial,status,source,notes) VALUES(?,?,?,'REAL',?)",(pidrow["id"],serial,status,flag+"; "+notes))
        serial_inserted+=1
con.commit()
report={"archivo":os.path.basename(xlsx),"productos":len(products),"productos_nuevos":created,"productos_actualizados":updated,
        "unidades_cutouts_seccionadores":len(serial_rows),"series_importadas":serial_inserted,
        "series_duplicadas":sorted(duplicates),"registros_sin_serie":sum(1 for _,s,_,_ in serial_rows if not s),
        "nota":"Las ubicaciones DEMO son propuestas, no verificadas físicamente. Revisa los códigos antes de operación real."}
with open(os.path.join(os.path.dirname(DB),"reporte_importacion_inventario.json"),"w",encoding="utf-8") as f: json.dump(report,f,ensure_ascii=False,indent=2)
print(json.dumps(report,ensure_ascii=False,indent=2))
con.close()
