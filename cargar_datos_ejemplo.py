#!/usr/bin/env python3
"""
Carga DATOS DE EJEMPLO en el WMS de IMG Equipamientos (octubre - noviembre 2026).

Uso (con el sistema detenido):
    .venv\\Scripts\\python.exe cargar_datos_ejemplo.py --reemplazar

- Guarda una copia de la base actual en la carpeta "respaldos".
- Crea una base nueva con: layout de ubicaciones fijas, 28 articulos de las 7 familias,
  proveedores, clientes, usuarios de ejemplo y ~2 meses de movimientos.
- Conserva los usuarios existentes (por ejemplo, el admin con su contrasena actual).
- Todas las operaciones pasan por las mismas reglas del sistema, asi que el kardex,
  los saldos por ubicacion y la auditoria quedan consistentes.

Usuarios de ejemplo (contrasena para todos: Img2026*):
    jefe.almacen  - Jefe de almacen
    operario1     - Operario de almacen
    operario2     - Operario de almacen
    gerencia      - Solo consulta
"""
import os
import random
import re
import sqlite3
import sys
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

import app as wms

PASSWORD = "Img2026*"
CLOCK = [datetime(2026, 10, 1, 7, 45)]
wms.now = lambda: CLOCK[0].strftime("%Y-%m-%d %H:%M:%S")


def at(day, hhmm):
    """Avanza el reloj simulado; nunca retrocede, para que la numeración siga el orden del tiempo."""
    h, m = map(int, hhmm.split(":"))
    target = datetime(day.year, day.month, day.day, h, m, random.randint(0, 59))
    if target <= CLOCK[0]:
        target = CLOCK[0] + timedelta(minutes=random.randint(4, 14))
    CLOCK[0] = target


SAMPLE_USERS = [("jefe.almacen", "Carlos Ramírez Soto", "JEFE"),
                ("operario1", "Luis Quispe Mamani", "OPERARIO"),
                ("operario2", "Jorge Huamán Ccori", "OPERARIO"),
                ("gerencia", "Gerencia Comercial", "CONSULTA")]

SUPPLIERS = [("Distribuidora Eléctrica del Sur S.A.C.", "20512345671", "Ana Torres", "054-281540"),
             ("Andes Power Equipment S.A.", "20498765432", "Ricardo Salas", "01-6154870"),
             ("Transformadores Lima S.A.C.", "20556677881", "Miguel Rojas", "01-4372210"),
             ("Ferretería Industrial El Perno E.I.R.L.", "20601234567", "Rosa Flores", "054-204315"),
             ("TeleCom Solutions Perú S.A.C.", "20609988776", "Diego Paredes", "01-7023355")]
CLIENTS = [("Electro Andina S.A.A.", "20100223344", "Ing. Pedro Valdivia", "054-382100"),
           ("Minera Cordillera Sur S.A.", "20455667788", "Ing. Marco Linares", "054-601200"),
           ("Constructora Volta Ingenieros S.A.C.", "20567890123", "Ing. Lucía Benavides", "01-2564890"),
           ("Agroindustrial Valle Verde S.A.", "20412398765", "Sr. Hugo Medina", "056-231450"),
           ("Consorcio Eléctrico Arequipa", "20611122233", "Ing. Sandra Chávez", "054-459870")]

# code, description, family, brand, model, unit, min, max, cost, fixed location, initial stock, serial prefix
PRODUCTS = [
    ("INT-VAC-24-630", "Interruptor de potencia en vacío 24 kV 630 A 25 kA", "Interruptores", "ABB", "VD4 24.06.25", "UND", 2, 6, 18500, "A-01", 4, "VD4"),
    ("INT-VAC-36-1250", "Interruptor de potencia en vacío 36 kV 1250 A 31.5 kA", "Interruptores", "Siemens", "3AH5", "UND", 1, 4, 26800, "A-01", 2, "3AH"),
    ("REC-OSM-27-RC10", "Reconectador automático OSM 27 kV 800 A con control RC-10", "Interruptores", "Noja Power", "OSM27-12-800", "UND", 1, 4, 42000, "A-02", 3, "N27"),
    ("REC-OSM-38-RC10", "Reconectador automático OSM 38 kV 800 A con control RC-10", "Interruptores", "Noja Power", "OSM38-12-800", "UND", 1, 3, 48500, "A-02", 2, "N38"),
    ("INT-TM-3P-160", "Interruptor termomagnético caja moldeada 3P 160 A", "Interruptores", "Schneider Electric", "NSX160F", "UND", 4, 15, 1450, "A-03", 10, ""),
    ("INT-TM-3P-400", "Interruptor termomagnético caja moldeada 3P 400 A", "Interruptores", "Schneider Electric", "NSX400N", "UND", 2, 8, 3900, "A-03", 5, ""),
    ("TR-TRI-100-229", "Transformador trifásico 100 kVA 22.9/0.38-0.22 kV", "Transformadores", "Delcrosa", "TT-100", "UND", 1, 3, 32000, "PA-01", 2, "D100"),
    ("TR-TRI-250-229", "Transformador trifásico 250 kVA 22.9/0.46 kV", "Transformadores", "Delcrosa", "TT-250", "UND", 1, 2, 54500, "PA-02", 2, "D250"),
    ("TR-MONO-25-132", "Transformador monofásico 25 kVA 13.2/0.46-0.23 kV", "Transformadores", "Delcrosa", "TM-25", "UND", 2, 6, 7800, "PA-03", 5, "D025"),
    ("TR-MONO-50-132", "Transformador monofásico 50 kVA 13.2/0.46-0.23 kV", "Transformadores", "Delcrosa", "TM-50", "UND", 2, 5, 11200, "PA-03", 3, "D050"),
    ("CEL-LLE-24", "Celda de llegada 24 kV con seccionador de potencia", "Celdas", "Schneider Electric", "SM6 IM", "UND", 1, 2, 55000, "PB-01", 2, "SM6L"),
    ("CEL-PROT-24", "Celda de protección con interruptor automático 24 kV", "Celdas", "Schneider Electric", "SM6 DM1-A", "UND", 1, 2, 68000, "PB-02", 1, "SM6P"),
    ("CEL-MED-24", "Celda de medición en media tensión 24 kV", "Celdas", "Schneider Electric", "SM6 GBC-A", "UND", 1, 2, 47000, "PB-03", 2, "SM6M"),
    ("SEC-CUT-27-100", "Seccionador fusible tipo cut-out 27 kV 100 A", "Seccionadores", "Hubbell", "CO-27-100", "UND", 10, 40, 680, "B-01", 32, ""),
    ("SEC-CUT-15-100", "Seccionador fusible tipo cut-out 15 kV 100 A", "Seccionadores", "Hubbell", "CO-15-100", "UND", 10, 40, 590, "B-01", 25, ""),
    ("SEC-UNI-24-630", "Seccionador unipolar de línea 24 kV 630 A", "Seccionadores", "Inael", "SU-24-630", "UND", 3, 12, 1350, "B-02", 9, ""),
    ("SEC-BAJ-36-400", "Seccionador bajo carga tripolar 36 kV 400 A", "Seccionadores", "ABB", "NAL 36", "UND", 1, 4, 9800, "B-03", 2, "NAL"),
    ("PAR-POL-21-10", "Pararrayos de óxido metálico polimérico 21 kV 10 kA", "Pararrayos", "Ohio Brass", "PDV-100 21", "UND", 12, 48, 390, "C-01", 36, ""),
    ("PAR-POL-12-10", "Pararrayos de óxido metálico polimérico 12 kV 10 kA", "Pararrayos", "Ohio Brass", "PDV-100 12", "UND", 12, 48, 320, "C-01", 30, ""),
    ("PAR-POR-36-10", "Pararrayos de porcelana 36 kV 10 kA", "Pararrayos", "Siemens", "3EP 36", "UND", 4, 16, 950, "C-02", 10, ""),
    ("MOD-4G-IND", "Módem industrial 4G LTE para telemetría de reconectadores", "Módems", "Teltonika", "RUT240", "UND", 4, 12, 1250, "C-03", 8, "RUT"),
    ("MOD-RS485-GPRS", "Módem GPRS con puerto RS-485 para medidores", "Módems", "Siemens", "MC55i", "UND", 3, 10, 890, "C-03", 6, ""),
    ("FER-PER-58X10", "Perno maquinado galvanizado 5/8\" x 10\" con tuerca", "Ferretería", "Fergasa", "PM-5/8x10", "UND", 100, 600, 3.5, "D-01", 420, ""),
    ("FER-ABR-1P", "Abrazadera de fierro galvanizado de 1 perno 5\"", "Ferretería", "Fergasa", "AB-1P-5", "UND", 50, 300, 8.9, "D-01", 180, ""),
    ("FER-ARA-57", "Arandela cuadrada plana galvanizada 57x57x5 mm", "Ferretería", "Fergasa", "AR-57", "UND", 200, 1000, 1.2, "D-02", 650, ""),
    ("FER-CON-DV", "Conector de doble vía para cable 2/0 AWG", "Ferretería", "Burndy", "KS-26", "UND", 50, 250, 6.8, "D-02", 140, ""),
    ("FER-CINTA-AIS", "Cinta aislante vinílica 3/4\" x 20 m", "Ferretería", "3M", "Super 33+", "ROLLO", 30, 150, 4.5, "D-03", 70, ""),
    ("FER-PRE-35", "Preformado de remate para cable de aluminio 35 mm²", "Ferretería", "Preformados Andinos", "PR-35", "UND", 40, 200, 12.5, "D-03", 120, ""),
]
SUPPLIER_BY_FAMILY = {"Interruptores": 1, "Transformadores": 2, "Celdas": 0, "Seccionadores": 0,
                      "Pararrayos": 0, "Módems": 4, "Ferretería": 3}
BIG = {"Transformadores", "Celdas"}


class Session:
    def __init__(self, username):
        self.username = username
        self.client = wms.app.test_client()
        self.token = None
        self.day = None

    def ensure_login(self, day):
        if self.day == day:
            return
        if self.day is not None:
            self.client.get("/logout")
        html = self.client.get("/login").get_data(as_text=True)
        self.token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        r = self.client.post("/login", data={"username": self.username, "password": PASSWORD, "csrf_token": self.token})
        assert r.status_code == 302, f"No se pudo iniciar sesión con {self.username}"
        html = self.client.get("/cuenta").get_data(as_text=True)
        self.token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        self.day = day

    def post(self, url, **data):
        data["csrf_token"] = self.token
        r = self.client.post(url, data=data, follow_redirects=True)
        body = r.get_data(as_text=True)
        if r.status_code != 200:
            raise RuntimeError(f"{url}: respuesta {r.status_code}")
        errors = re.findall(r'class="flash error">([^<]+)<', body)
        if errors:
            raise RuntimeError(f"{url} {data.get('product_id', '')}: {errors[0]}")
        return body


def main():
    if "--reemplazar" not in sys.argv:
        print(__doc__)
        raise SystemExit("Agrega --reemplazar para confirmar. Se guardará un respaldo de la base actual.")
    random.seed(2026)
    keep_users = []
    if os.path.exists(wms.DB):
        backup = wms.backup_db("antes_datos_ejemplo")
        print(f"Respaldo de la base actual: {backup}")
        con = sqlite3.connect(wms.DB)
        con.row_factory = sqlite3.Row
        try:
            keep_users = [dict(r) for r in con.execute(
                "SELECT username,password_hash,role,full_name,active,must_change,created_at,last_login FROM users")]
        except sqlite3.OperationalError:
            keep_users = []
        con.close()
        os.remove(wms.DB)
    wms.init_db()
    with wms.db() as c:
        c.execute("DELETE FROM users")
        for u in keep_users:
            if u["username"] in {s[0] for s in SAMPLE_USERS} or not u["password_hash"]:
                continue
            c.execute("""INSERT INTO users(username,password,password_hash,role,full_name,active,must_change,created_at,last_login)
                         VALUES(?,'',?,?,?,?,?,?,?)""", (u["username"], u["password_hash"], u["role"], u["full_name"],
                                                         u["active"], u["must_change"], u["created_at"], u["last_login"]))
        if not c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone():
            c.execute("""INSERT INTO users(username,password,password_hash,role,full_name,active,must_change,created_at)
                         VALUES('admin','',?,'ADMIN','Administrador del sistema',1,1,?)""",
                      (generate_password_hash("admin123"), "2026-10-01 07:40:00"))
        for username, name, role in SAMPLE_USERS:
            c.execute("""INSERT INTO users(username,password,password_hash,role,full_name,active,must_change,created_at)
                         VALUES(?,'',?,?,?,1,0,?)""", (username, generate_password_hash(PASSWORD), role, name, "2026-10-01 07:42:00"))
            c.execute("""INSERT INTO audit_log(ts,username,full_name,role,action,module,ref,detail,ip)
                         VALUES(?,?,?,?,?,?,?,?,?)""", ("2026-10-01 07:42:00", "admin", "Administrador del sistema", "ADMIN",
                                                         "CREAR", "Usuarios", username, f"{name} · {wms.ROLES[role]}", "192.168.1.10"))
        locs = {r["code"]: r["id"] for r in c.execute("SELECT id, code FROM locations")}

    jefe, op1, op2 = Session("jefe.almacen"), Session("operario1"), Session("operario2")
    d0 = datetime(2026, 10, 1)

    # --- Maestros (1 de octubre)
    jefe.ensure_login(d0)
    at(d0, "07:55")
    for name, ruc, contact, phone in SUPPLIERS:
        jefe.post("/terceros/PROVEEDOR", name=name, tax_id=ruc, contact=contact, phone=phone)
    for name, ruc, contact, phone in CLIENTS:
        jefe.post("/terceros/CLIENTE", name=name, tax_id=ruc, contact=contact, phone=phone)
    at(d0, "08:10")
    for i, p in enumerate(PRODUCTS):
        code, desc, fam, brand, model, unit, mn, mx, cost, loc, _, _ = p
        CLOCK[0] += timedelta(minutes=2)
        jefe.post("/articulos", code=code, description=desc, category=fam, brand=brand, model=model, unit=unit,
                  min_stock=mn, max_stock=mx, unit_cost=cost, location_id=locs[loc],
                  barcode=f"7750{1000 + i:04d}{(i * 7) % 10}")
    with wms.db() as c:
        pid = {r["code"]: r["id"] for r in c.execute("SELECT id, code FROM products")}
    info = {p[0]: p for p in PRODUCTS}
    serial_seq = {}

    def serials_for(code, qty):
        prefix = info[code][11]
        if not prefix:
            return ""
        out = []
        for _ in range(int(qty)):
            serial_seq[code] = serial_seq.get(code, 0) + 1
            out.append(f"{prefix}-26{serial_seq[code]:04d}")
        return "\n".join(out)

    def stock(code):
        with wms.db() as c:
            return c.execute("SELECT stock FROM products WHERE code=?", (code,)).fetchone()["stock"]

    def avail_serials(code, loc_code, qty):
        if not info[code][11]:
            return ""
        with wms.db() as c:
            rows = c.execute("""SELECT serial FROM serials WHERE product_id=? AND status='DISPONIBLE' AND location_id=?
                                ORDER BY serial LIMIT ?""", (pid[code], locs[loc_code], int(qty))).fetchall()
        return "\n".join(r["serial"] for r in rows)

    # --- Inventario inicial (1 de octubre, carga física verificada)
    at(d0, "09:30")
    for code, *_ in PRODUCTS:
        p = info[code]
        CLOCK[0] += timedelta(minutes=3)
        jefe.post("/entrada", product_id=pid[code], qty=p[10], assign_mode="now", location_id=locs[p[9]],
                  reference="INV-INICIAL-2026", counterparty="Inventario inicial (conteo físico 30/09)",
                  responsible="Carlos Ramírez Soto", serials=serials_for(code, p[10]),
                  notes="Saldo inicial verificado en conteo físico antes de la implementación del WMS")

    # --- Operación diaria: 2 de octubre al 28 de noviembre
    op_counter, oc_counter, gr_counter = [100], [40], [5200]
    days = [d0 + timedelta(days=i) for i in range(1, 59)]
    days = [d for d in days if d.weekday() < 5]
    pending_po = []  # (arrival_day, code, qty, supplier, oc)
    freeze_replenish = datetime(2026, 11, 16)
    no_replenish = {"CEL-MED-24", "REC-OSM-38-RC10", "FER-CINTA-AIS", "MOD-RS485-GPRS"}

    def do_exit(sess, day, code, qty, client, op, from_dispatch):
        fixed = info[code][9]
        origin = fixed
        if from_dispatch:
            at(day, f"{random.randint(9, 11)}:{random.randint(0, 59):02d}")
            sess.post("/traslados", product_id=pid[code], from_location=locs[fixed], to_location=locs["DES-01"], qty=qty,
                      notes=f"Preparación de pedido {op}")
            origin = "DES-01"
        at(day, f"{random.randint(14, 16)}:{random.randint(0, 59):02d}")
        gr_counter[0] += 1
        sess.post("/salida", product_id=pid[code], origin=locs[origin], qty=qty, counterparty=client,
                  reference=f"{op} / GR 001-{gr_counter[0]:06d}", receiver=random.choice(
                      ["Ing. Pedro Valdivia", "Sr. Raúl Condori", "Ing. Lucía Benavides", "Téc. Mario Apaza", "Sr. Hugo Medina"]),
                  responsible=sess.username == "operario1" and "Luis Quispe Mamani" or "Jorge Huamán Ccori",
                  serials=avail_serials(code, origin, qty))

    def day_(m, d):
        return datetime(2026, m, d)

    def specials(day):
        if day == day_(11, 18):
            # Ajuste por pararrayo dañado
            jefe.ensure_login(day_(11, 18))
            at(day_(11, 18), "10:20")
            cur = stock("PAR-POR-36-10")
            with wms.db() as c:
                q = wms.loc_qty(c, pid["PAR-POR-36-10"], locs["C-02"])
            jefe.post("/ajustes", product_id=pid["PAR-POR-36-10"], place=locs["C-02"], counted=max(q - 1, 0),
                      reason="Unidad con porcelana fisurada detectada en inspección; se da de baja y se reclama al proveedor")
        if day == day_(11, 20):
            # Mercadería guardada fuera de su ubicación fija (rack B-02 lleno)
            op2.ensure_login(day_(11, 20))
            at(day_(11, 20), "09:05")
            op2.post("/entrada", product_id=pid["SEC-UNI-24-630"], qty=4, assign_mode="later",
                     reference="OC-2026-0099 / GR proveedor 002-4471", counterparty=SUPPLIERS[0][0],
                     responsible="Jorge Huamán Ccori")
            at(day_(11, 20), "11:40")
            op2.post("/ubicar", product_id=pid["SEC-UNI-24-630"], location_id=locs["B-03"], qty=4)
        if day == day_(11, 24):
            for code in ("FER-CINTA-AIS", "MOD-RS485-GPRS"):
                target = info[code][6] - (5 if code == "FER-CINTA-AIS" else 1)
                qty = stock(code) - target
                if qty > 0:
                    op_counter[0] += 1
                    do_exit(op2, day_(11, 24), code, qty, CLIENTS[2][0], f"OP-2026-{op_counter[0]:04d}", False)
        if day == day_(11, 25):
            for code, client in [("CEL-MED-24", CLIENTS[1][0]), ("REC-OSM-38-RC10", CLIENTS[0][0])]:
                while stock(code) > (0 if code == "CEL-MED-24" else 1):
                    op_counter[0] += 1
                    do_exit(op1, day_(11, 25), code, 1, client, f"OP-2026-{op_counter[0]:04d}", True)
        if day == day_(11, 26):
            # Compra grande de pararrayos (sobre el máximo)
            op1.ensure_login(day_(11, 26))
            at(day_(11, 26), "08:50")
            op1.post("/entrada", product_id=pid["PAR-POL-21-10"], qty=30, assign_mode="now", location_id=locs["C-01"],
                     reference="OC-2026-0101 / GR proveedor 004-1187", counterparty=SUPPLIERS[0][0],
                     responsible="Luis Quispe Mamani", notes="Compra por volumen con descuento del proveedor")
        if day == day_(11, 27):
            # Recepciones recientes todavía sin ubicar
            op2.ensure_login(day_(11, 27))
            at(day_(11, 27), "16:30")
            op2.post("/entrada", product_id=pid["FER-ARA-57"], qty=500, assign_mode="later",
                     reference="OC-2026-0102 / GR proveedor 001-8820", counterparty=SUPPLIERS[3][0], responsible="Jorge Huamán Ccori")
        if day == day_(11, 27):
            op1.ensure_login(day_(11, 27))
            at(day_(11, 27), "17:20")
            op1.post("/entrada", product_id=pid["MOD-4G-IND"], qty=4, assign_mode="later",
                     reference="OC-2026-0103 / GR proveedor 007-0345", counterparty=SUPPLIERS[4][0],
                     responsible="Luis Quispe Mamani", serials=serials_for("MOD-4G-IND", 4))

    for day in days:
        # Llegada de órdenes de compra
        for item in [x for x in pending_po if x[0] == day]:
            _, code, qty, sup, oc = item
            fam = info[code][2]
            sess = op1 if fam != "Ferretería" else op2
            sess.ensure_login(day)
            at(day, f"{random.randint(8, 10)}:{random.randint(0, 59):02d}")
            gr_counter[0] += 1
            later = fam == "Ferretería"
            sess.post("/entrada", product_id=pid[code], qty=qty, assign_mode="later" if later else "now",
                      location_id=locs[info[code][9]], reference=f"{oc} / GR proveedor {random.randint(1, 9):03d}-{random.randint(1000, 9999)}",
                      counterparty=SUPPLIERS[sup][0], responsible=sess is op1 and "Luis Quispe Mamani" or "Jorge Huamán Ccori",
                      serials=serials_for(code, qty))
            if later:
                at(day, f"{random.randint(15, 17)}:{random.randint(0, 59):02d}")
                sess.post("/ubicar", product_id=pid[code], location_id=locs[info[code][9]], qty=qty)
            pending_po.remove(item)
        # Pedidos de clientes (aprox. 1 por día hábil)
        if random.random() < 0.85:
            op_counter[0] += 1
            op = f"OP-2026-{op_counter[0]:04d}"
            client = random.choice(CLIENTS)[0]
            lines = random.sample([p[0] for p in PRODUCTS], k=random.choice([1, 1, 2, 2, 3]))
            sess = random.choice([op1, op2])
            sess.ensure_login(day)
            for code in lines:
                fam, mn = info[code][2], info[code][6]
                st = stock(code)
                if fam == "Ferretería":
                    qty = random.choice([10, 20, 25, 30, 40, 50, 60, 80])
                elif fam in ("Seccionadores", "Pararrayos"):
                    qty = random.choice([2, 3, 4, 6]) if mn >= 10 else 1
                else:
                    qty = 1
                floor = mn if day < datetime(2026, 11, 18) or code not in no_replenish else 0
                if st - qty < floor + (1 if fam in BIG else 0) * 0:
                    continue
                if st - qty < 0:
                    continue
                do_exit(sess, day, code, qty, client, op, from_dispatch=fam in BIG or code.startswith("REC"))
        # Reposición los lunes (el jefe emite OC; llega 2-3 días después)
        if day.weekday() == 0 and day < freeze_replenish:
            jefe.ensure_login(day)
            for code, *_ in PRODUCTS:
                p = info[code]
                if code in no_replenish and day > datetime(2026, 11, 1):
                    continue
                if any(x[1] == code for x in pending_po):
                    continue
                st = stock(code)
                if st <= p[6] * 1.3 + (1 if p[2] in BIG else 0):
                    qty = max(int(p[7] * 0.85 - st), 1)
                    oc_counter[0] += 1
                    pending_po.append((day + timedelta(days=random.choice([2, 3])), code, qty,
                                       SUPPLIER_BY_FAMILY[p[2]], f"OC-2026-{oc_counter[0]:04d}"))
        specials(day)

    # Consulta de gerencia y exportación del reporte de saldos
    ger = Session("gerencia")
    ger.ensure_login(day_(11, 27))
    at(day_(11, 27), "18:05")
    ger.client.get("/reportes/saldos?export=xlsx")
    for s in (jefe, op1, op2, ger):
        CLOCK[0] += timedelta(minutes=5)
        s.client.get("/logout")

    with wms.db() as c:
        n = {t: c.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"]
             for t in ("products", "movements", "serials", "audit_log", "counterparties", "users")}
    print("Datos de ejemplo cargados:", n)


if __name__ == "__main__":
    main()
