# IMG Equipamientos S.A.C. - WMS v3.0
# Sistema de gestion de almacen (Flask + SQLite).
#
# Novedades v3:
# - Familias de producto: Interruptores, Transformadores, Celdas, Seccionadores,
#   Pararrayos, Modems y Ferreteria.
# - Ingreso con asignacion de ubicacion en el mismo registro o posterior
#   ("Pendientes de ubicar").
# - Stock por ubicacion consistente en entradas, salidas, traslados y ajustes.
# - Reporte de saldos filtrable (por articulo o por ubicacion) con exportacion a Excel.
# - Alertas de stock minimo y maximo.
# - Auditoria completa: quien hizo que, cuando y desde que equipo.
# - Usuarios con roles y contrasenas cifradas; proteccion CSRF; respaldos automaticos.
import csv
import io
import os
import secrets
import sqlite3
import threading
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("WMS_DB", os.path.join(APP_DIR, "wms_img.db"))
BACKUP_DIR = os.path.join(APP_DIR, "respaldos")
VERSION = "3.0"
COMPANY = "IMG Equipamientos S.A.C."

FAMILIES = ["Interruptores", "Transformadores", "Celdas", "Seccionadores",
            "Pararrayos", "Módems", "Ferretería"]
ROLES = {"ADMIN": "Administrador", "JEFE": "Jefe de almacén",
         "OPERARIO": "Operario de almacén", "CONSULTA": "Solo consulta"}
LOCATION_TYPES = ["Rack", "Piso", "Recepción", "Despacho", "Embalaje", "Cuarentena"]
UNITS = ["UND", "JGO", "KIT", "M", "KG", "CAJA", "ROLLO", "PAR"]
KINDS = {"ENTRADA": "Entrada", "SALIDA": "Salida", "UBICACION": "Ubicación",
         "TRASLADO": "Traslado", "AJUSTE": "Ajuste"}

OPERATE = ("ADMIN", "JEFE", "OPERARIO")
MANAGE = ("ADMIN", "JEFE")
ADMIN = ("ADMIN",)
EPS = 1e-9


def _secret_key():
    env = os.environ.get("WMS_SECRET")
    if env:
        return env
    path = os.path.join(APP_DIR, ".secret_key")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            key = fh.read().strip()
            if key:
                return key
    key = secrets.token_hex(32)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(key)
    return key


app = Flask(__name__)
app.secret_key = _secret_key()
app.config.update(PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


class UserError(Exception):
    """Error de validacion que se muestra al usuario y revierte la transaccion."""


# --------------------------------------------------------------------------- BD
@contextmanager
def db():
    con = sqlite3.connect(DB, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, role TEXT);
CREATE TABLE IF NOT EXISTS locations(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, description TEXT);
CREATE TABLE IF NOT EXISTS counterparties(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, tax_id TEXT,
  contact TEXT, phone TEXT, email TEXT, address TEXT, UNIQUE(kind,name));
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, barcode TEXT UNIQUE, description TEXT NOT NULL,
  brand TEXT, model TEXT, unit TEXT DEFAULT 'UND', category TEXT, min_stock REAL DEFAULT 0,
  location_id INTEGER, stock REAL DEFAULT 0, active INTEGER DEFAULT 1,
  FOREIGN KEY(location_id) REFERENCES locations(id));
CREATE TABLE IF NOT EXISTS movements(
  id INTEGER PRIMARY KEY, date TEXT NOT NULL, kind TEXT NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, reference TEXT, counterparty TEXT, responsible TEXT, receiver TEXT,
  notes TEXT, user TEXT, stock_before REAL, stock_after REAL,
  FOREIGN KEY(product_id) REFERENCES products(id));
CREATE TABLE IF NOT EXISTS adjustments(
  id INTEGER PRIMARY KEY, date TEXT, product_id INTEGER, old_stock REAL, new_stock REAL,
  reason TEXT, responsible TEXT);
CREATE TABLE IF NOT EXISTS stock_locations(
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, location_id INTEGER NOT NULL,
  qty REAL NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT 'REAL',
  UNIQUE(product_id, location_id),
  FOREIGN KEY(product_id) REFERENCES products(id),
  FOREIGN KEY(location_id) REFERENCES locations(id));
CREATE TABLE IF NOT EXISTS serials(
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, serial TEXT,
  status TEXT NOT NULL DEFAULT 'DISPONIBLE', location_id INTEGER,
  source TEXT NOT NULL DEFAULT 'REAL', notes TEXT,
  FOREIGN KEY(product_id) REFERENCES products(id),
  FOREIGN KEY(location_id) REFERENCES locations(id));
CREATE INDEX IF NOT EXISTS idx_serials_serial ON serials(serial);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, username TEXT, full_name TEXT, role TEXT,
  action TEXT NOT NULL, module TEXT, ref TEXT, detail TEXT, ip TEXT);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_mov_product ON movements(product_id);
"""

MIGRATIONS = {
    "users": [("password_hash", "TEXT"), ("full_name", "TEXT"), ("active", "INTEGER DEFAULT 1"),
              ("must_change", "INTEGER DEFAULT 0"), ("created_at", "TEXT"), ("last_login", "TEXT")],
    "products": [("max_stock", "REAL DEFAULT 0"),
                 ("unit_cost", "REAL DEFAULT 0"), ("notes", "TEXT"), ("created_at", "TEXT"),
                 ("updated_at", "TEXT")],
    "locations": [("zone", "TEXT"), ("loc_type", "TEXT DEFAULT 'Rack'"), ("active", "INTEGER DEFAULT 1")],
    "movements": [("location_id", "INTEGER"), ("to_location_id", "INTEGER")],
    "counterparties": [("active", "INTEGER DEFAULT 1")],
    "serials": [("movement_in", "INTEGER"), ("movement_out", "INTEGER"), ("created_at", "TEXT")],
}

DEFAULT_LOCATIONS = (
    [("REC-01", "Zona de recepción", "Estacionamiento", "Recepción"),
     ("DES-01", "Zona de despacho", "Estacionamiento", "Despacho"),
     ("EMB-01", "Zona de embalaje", "Embalaje", "Embalaje"),
     ("CUA-01", "Cuarentena / inspección", "Recepción", "Cuarentena")]
    + [(f"{r}-{n:02d}", f"Rack {r} · módulo {n}", f"Rack {r}", "Rack") for r in "ABCD" for n in range(1, 4)]
    + [(f"PA-{n:02d}", f"Zona de piso A · posición {n}", "Piso A", "Piso") for n in range(1, 4)]
    + [(f"PB-{n:02d}", f"Zona de piso B · posición {n}", "Piso B", "Piso") for n in range(1, 5)]
)


def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            existing = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols:
                if col not in existing:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # Contrasenas heredadas en texto plano -> hash (se obliga a cambiarlas).
        for u in c.execute("SELECT id,password,role FROM users WHERE password_hash IS NULL OR password_hash=''").fetchall():
            c.execute("UPDATE users SET password_hash=?, password='', must_change=1 WHERE id=?",
                      (generate_password_hash(u["password"] or secrets.token_hex(8)), u["id"]))
        c.execute("UPDATE users SET role='ADMIN' WHERE lower(role)='admin'")
        c.execute("UPDATE users SET role='OPERARIO' WHERE role IS NULL OR role NOT IN ('ADMIN','JEFE','OPERARIO','CONSULTA')")
        c.execute("UPDATE users SET full_name=username WHERE full_name IS NULL OR full_name=''")
        c.execute("UPDATE users SET active=1 WHERE active IS NULL")
        if not c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            c.execute("""INSERT INTO users(username,password,password_hash,role,full_name,active,must_change,created_at)
                         VALUES('admin','',?,'ADMIN','Administrador del sistema',1,1,?)""",
                      (generate_password_hash("admin123"), now()))
        codes = [r["code"] for r in c.execute("SELECT code FROM locations")]
        legacy = {"A1", "B1", "C1", "D1"}
        if all(code in legacy or code.startswith("DEMO-") for code in codes):
            # Base nueva o solo ubicaciones de la version anterior: crear el layout del almacen.
            c.executemany("INSERT OR IGNORE INTO locations(code,description,zone,loc_type,active) VALUES(?,?,?,?,1)",
                          DEFAULT_LOCATIONS)
        c.execute("UPDATE locations SET active=1 WHERE active IS NULL")
        c.execute("UPDATE locations SET loc_type='Rack' WHERE loc_type IS NULL OR loc_type=''")
        c.execute("UPDATE products SET max_stock=0 WHERE max_stock IS NULL")
        c.execute("UPDATE products SET unit_cost=0 WHERE unit_cost IS NULL")
        c.execute("UPDATE counterparties SET active=1 WHERE active IS NULL")


def backup_db(tag="auto"):
    """Copia consistente de la base usando la API de respaldo de SQLite."""
    if not os.path.exists(DB):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, f"wms_img_{datetime.now():%Y%m%d_%H%M%S}_{tag}.db")
    src = sqlite3.connect(DB)
    dst = sqlite3.connect(path)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    autos = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith("_auto.db"))
    for old in autos[:-30]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old))
        except OSError:
            pass
    return path


# ------------------------------------------------------------------ utilidades
def fnum(v, dec=2):
    if v is None or v == "":
        return ""
    v = float(v)
    if abs(v - round(v)) < EPS:
        return f"{int(round(v)):,}"
    return f"{v:,.{dec}f}".rstrip("0").rstrip(".")


def fmoney(v):
    return f"S/ {float(v or 0):,.2f}"


app.jinja_env.filters["num"] = fnum
app.jinja_env.filters["money"] = fmoney


def to_float(value, field, allow_zero=False, required=True):
    if value in (None, ""):
        if required:
            raise UserError(f"Ingresa {field}.")
        return 0.0
    try:
        v = float(str(value).replace(",", "."))
    except ValueError:
        raise UserError(f"{field.capitalize()} debe ser un número.")
    if v < 0 or (v == 0 and not allow_zero):
        raise UserError(f"{field.capitalize()} debe ser mayor que cero." if not allow_zero
                        else f"{field.capitalize()} no puede ser negativo.")
    return v


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def clean(value):
    return (value or "").strip()


def product_status(stock, mn, mx):
    stock, mn, mx = float(stock or 0), float(mn or 0), float(mx or 0)
    if stock <= EPS:
        return "Sin stock"
    if mn > 0 and stock <= mn + EPS:
        return "Bajo mínimo"
    if mx > 0 and stock > mx + EPS:
        return "Sobre máximo"
    return "Normal"


def client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr or "")


def audit(c, action, module, ref="", detail="", username=None):
    u = getattr(g, "user", None)
    c.execute("""INSERT INTO audit_log(ts,username,full_name,role,action,module,ref,detail,ip)
                 VALUES(?,?,?,?,?,?,?,?,?)""",
              (now(), username or (u["username"] if u else ""), u["full_name"] if u else "",
               u["role"] if u else "", action, module, ref, detail, client_ip()))


# ----------------------------------------------------------- stock por ubicacion
def get_product(c, pid, active_only=True):
    sql = "SELECT * FROM products WHERE id=?" + (" AND active=1" if active_only else "")
    p = c.execute(sql, (pid,)).fetchone()
    if not p:
        raise UserError("Selecciona un artículo válido de la lista.")
    return p


def get_location(c, lid):
    loc = c.execute("SELECT * FROM locations WHERE id=? AND active=1", (lid,)).fetchone()
    if not loc:
        raise UserError("Selecciona una ubicación válida.")
    return loc


def loc_qty(c, pid, lid):
    r = c.execute("SELECT qty FROM stock_locations WHERE product_id=? AND location_id=?", (pid, lid)).fetchone()
    return float(r["qty"]) if r else 0.0


def located_total(c, pid):
    return float(c.execute("SELECT COALESCE(SUM(qty),0) n FROM stock_locations WHERE product_id=?",
                           (pid,)).fetchone()["n"])


def pending_qty(c, p):
    return max(float(p["stock"] or 0) - located_total(c, p["id"]), 0.0)


def put_loc(c, pid, lid, qty):
    c.execute("""INSERT INTO stock_locations(product_id,location_id,qty,source) VALUES(?,?,?,'REAL')
                 ON CONFLICT(product_id,location_id) DO UPDATE SET qty=qty+excluded.qty""", (pid, lid, qty))


def take_loc(c, pid, lid, qty, code=""):
    available = loc_qty(c, pid, lid)
    if qty > available + EPS:
        raise UserError(f"Stock insuficiente en {code or 'la ubicación'}: disponible {fnum(available)}.")
    c.execute("UPDATE stock_locations SET qty=qty-? WHERE product_id=? AND location_id=?", (qty, pid, lid))
    c.execute("DELETE FROM stock_locations WHERE product_id=? AND location_id=? AND qty<=?", (pid, lid, EPS))


def add_movement(c, kind, p, qty, before, after, **kw):
    cur = c.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,counterparty,responsible,receiver,
                       notes,user,stock_before,stock_after,location_id,to_location_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (now(), kind, p["id"], qty, kw.get("reference"), kw.get("counterparty"),
                     kw.get("responsible") or g.user["full_name"], kw.get("receiver"), kw.get("notes"),
                     g.user["username"], before, after, kw.get("location_id"), kw.get("to_location_id")))
    return cur.lastrowid


def catalog(c):
    """Datos de articulos para los formularios (busqueda, stock por ubicacion)."""
    prods = c.execute("""SELECT p.id,p.code,p.description,p.barcode,p.unit,p.stock,p.min_stock,p.max_stock,
                         p.category,p.location_id,l.code defloc FROM products p
                         LEFT JOIN locations l ON l.id=p.location_id WHERE p.active=1 ORDER BY p.description""").fetchall()
    locs = {}
    for r in c.execute("""SELECT sl.product_id,sl.location_id,sl.qty,l.code FROM stock_locations sl
                          JOIN locations l ON l.id=sl.location_id WHERE sl.qty>0 ORDER BY l.code"""):
        locs.setdefault(r["product_id"], []).append({"id": r["location_id"], "code": r["code"], "qty": r["qty"]})
    out = []
    for p in prods:
        pl = locs.get(p["id"], [])
        located = sum(x["qty"] for x in pl)
        out.append({"id": p["id"], "code": p["code"], "desc": p["description"], "barcode": p["barcode"] or "",
                    "unit": p["unit"] or "UND", "stock": p["stock"] or 0, "min": p["min_stock"] or 0,
                    "max": p["max_stock"] or 0, "family": p["category"] or "", "defloc": p["location_id"],
                    "deflocCode": p["defloc"] or "", "pending": max((p["stock"] or 0) - located, 0), "locs": pl})
    return out


def active_locations(c):
    return c.execute("SELECT * FROM locations WHERE active=1 ORDER BY code").fetchall()


# --------------------------------------------------------------- seguridad
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


app.jinja_env.globals.update(csrf_token=csrf_token, FAMILIES=FAMILIES, ROLES=ROLES, KINDS=KINDS,
                             LOCATION_TYPES=LOCATION_TYPES, UNITS=UNITS, VERSION=VERSION, COMPANY=COMPANY)


@app.context_processor
def inject_helpers():
    def can(*roles):
        u = getattr(g, "user", None)
        return bool(u and u["role"] in roles)
    alerts = 0
    if getattr(g, "user", None):
        with db() as c:
            alerts = c.execute("""SELECT COUNT(*) n FROM products WHERE active=1 AND
                ((min_stock>0 AND stock<=min_stock) OR (max_stock>0 AND stock>max_stock))""").fetchone()["n"]
    return {"can": can, "alert_count": alerts, "OPERATE": OPERATE, "MANAGE": MANAGE, "ADMIN": ADMIN}


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("uid")
    if uid:
        with db() as c:
            u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if u:
            g.user = u
        else:
            session.clear()
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not token or token != session.get("_csrf"):
            abort(400, "La sesión del formulario expiró. Vuelve a cargar la página e inténtalo de nuevo.")
    if g.user and g.user["must_change"] and request.endpoint not in ("account", "logout", "static"):
        return redirect(url_for("account"))


def login_required(f):
    @wraps(f)
    def wrap(*a, **kw):
        if not g.user:
            return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))
        return f(*a, **kw)
    return wrap


def roles(*allowed):
    def deco(f):
        @wraps(f)
        def wrap(*a, **kw):
            if not g.user:
                return redirect(url_for("login"))
            if g.user["role"] not in allowed:
                flash("Tu perfil no tiene permiso para esta opción.", "error")
                return redirect(url_for("index"))
            return f(*a, **kw)
        return wrap
    return deco


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, message=getattr(e, "description", "Solicitud no válida.")), 400


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="La página solicitada no existe."), 404


# ----------------------------------------------------------- exportaciones
def export_response(fmt, title, headers, rows, filename, filters=""):
    with db() as c:
        audit(c, "EXPORTAR", title, filename, f"Formato {fmt.upper()}; {len(rows)} filas; filtros: {filters or 'ninguno'}")
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if fmt == "csv":
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(headers)
        w.writerows(rows)
        return Response("﻿" + out.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename={filename}_{stamp}.csv"})
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws["A1"] = f"{COMPANY} · {title}"
    ws["A1"].font = Font(bold=True, size=14, color="1E3A5F")
    ws["A2"] = f"Generado: {datetime.now():%d/%m/%Y %H:%M} por {g.user['full_name']} ({g.user['username']})"
    ws["A3"] = f"Filtros: {filters or 'ninguno'}"
    for cell in ("A2", "A3"):
        ws[cell].font = Font(italic=True, color="667085")
    head_row = 5
    fill = PatternFill("solid", fgColor="1E3A5F")
    for i, h in enumerate(headers, 1):
        cell = ws.cell(row=head_row, column=i, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for r, row in enumerate(rows, head_row + 1):
        for i, v in enumerate(row, 1):
            ws.cell(row=r, column=i, value=v)
    for i, h in enumerate(headers, 1):
        width = max([len(str(h))] + [len(str(row[i - 1])) for row in rows[:500] if row[i - 1] is not None])
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = ws.cell(row=head_row + 1, column=1)
    if rows:
        ws.auto_filter.ref = f"A{head_row}:{get_column_letter(len(headers))}{head_row + len(rows)}"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{filename}_{stamp}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def describe_filters(pairs):
    return "; ".join(f"{k}: {v}" for k, v in pairs if v)


# ===================================================================== RUTAS
@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = clean(request.form.get("username")).lower()
        password = request.form.get("password", "")
        with db() as c:
            u = c.execute("SELECT * FROM users WHERE lower(username)=?", (username,)).fetchone()
            if u and u["active"] and check_password_hash(u["password_hash"] or "", password):
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                g.user = u
                c.execute("UPDATE users SET last_login=? WHERE id=?", (now(), u["id"]))
                audit(c, "INICIO DE SESIÓN", "Seguridad", u["username"], "Acceso correcto")
                nxt = request.args.get("next") or ""
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
            audit(c, "ACCESO FALLIDO", "Seguridad", username,
                  "Usuario inactivo" if u and not u["active"] else "Usuario o contraseña incorrectos",
                  username=username)
        flash("Usuario o contraseña incorrectos.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    if g.user:
        with db() as c:
            audit(c, "CIERRE DE SESIÓN", "Seguridad", g.user["username"])
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("login"))


@app.route("/cuenta", methods=["GET", "POST"], endpoint="account")
@login_required
def account():
    if request.method == "POST":
        cur, new, rep = (request.form.get(k, "") for k in ("current", "new", "repeat"))
        try:
            if not check_password_hash(g.user["password_hash"], cur):
                raise UserError("La contraseña actual no es correcta.")
            if len(new) < 8:
                raise UserError("La nueva contraseña debe tener al menos 8 caracteres.")
            if new != rep:
                raise UserError("Las contraseñas nuevas no coinciden.")
            if new == cur:
                raise UserError("La nueva contraseña debe ser distinta de la actual.")
            with db() as c:
                c.execute("UPDATE users SET password_hash=?, must_change=0 WHERE id=?",
                          (generate_password_hash(new), g.user["id"]))
                audit(c, "CAMBIO DE CONTRASEÑA", "Seguridad", g.user["username"])
            flash("Contraseña actualizada.", "success")
            return redirect(url_for("index"))
        except UserError as e:
            flash(str(e), "error")
    return render_template("account.html")


@app.route("/")
@login_required
def index():
    today = datetime.now().strftime("%Y-%m-%d")
    with db() as c:
        prods = c.execute("SELECT id,code,description,unit,stock,min_stock,max_stock,unit_cost FROM products WHERE active=1").fetchall()
        located = {r["product_id"]: r["q"] for r in c.execute(
            "SELECT product_id, SUM(qty) q FROM stock_locations GROUP BY product_id")}
        low = [p for p in prods if p["min_stock"] and (p["stock"] or 0) <= p["min_stock"] + EPS]
        high = [p for p in prods if p["max_stock"] and p["stock"] > p["max_stock"] + EPS]
        pending = [(p, p["stock"] - located.get(p["id"], 0)) for p in prods
                   if p["stock"] - located.get(p["id"], 0) > EPS]
        stats = {
            "products": len(prods),
            "units": sum(p["stock"] or 0 for p in prods),
            "value": sum((p["stock"] or 0) * (p["unit_cost"] or 0) for p in prods),
            "low": len(low), "high": len(high), "pending": len(pending),
            "in": c.execute("SELECT COUNT(*) n FROM movements WHERE kind='ENTRADA' AND date LIKE ?", (today + "%",)).fetchone()["n"],
            "out": c.execute("SELECT COUNT(*) n FROM movements WHERE kind='SALIDA' AND date LIKE ?", (today + "%",)).fetchone()["n"],
        }
        recent = c.execute("""SELECT m.*,p.code,p.description,p.unit,l.code loc,t.code toloc FROM movements m
                              JOIN products p ON p.id=m.product_id LEFT JOIN locations l ON l.id=m.location_id
                              LEFT JOIN locations t ON t.id=m.to_location_id ORDER BY m.date DESC, m.id DESC LIMIT 10""").fetchall()
        families = c.execute("""SELECT COALESCE(NULLIF(category,''),'Sin familia') fam, COUNT(*) skus, SUM(stock) units
                                FROM products WHERE active=1 GROUP BY fam ORDER BY fam""").fetchall()
    return render_template("index.html", stats=stats, recent=recent, low=low[:6], high=high[:6],
                           pending=pending[:6], families=families)


# ------------------------------------------------------------- articulos
PRODUCT_FIELDS = [("code", "Código"), ("barcode", "Código de barras"), ("description", "Descripción"),
                  ("category", "Familia"), ("brand", "Marca"), ("model", "Modelo"), ("unit", "Unidad"),
                  ("min_stock", "Stock mínimo"), ("max_stock", "Stock máximo"),
                  ("unit_cost", "Costo unitario"), ("location_id", "Ubicación fija"), ("notes", "Notas")]


def read_product_form(c):
    f = request.form
    data = {
        "code": clean(f.get("code")).upper(), "barcode": clean(f.get("barcode")) or None,
        "description": clean(f.get("description")), "category": clean(f.get("category")),
        "brand": clean(f.get("brand")), "model": clean(f.get("model")), "unit": clean(f.get("unit")) or "UND",
        "notes": clean(f.get("notes")),
        "min_stock": to_float(f.get("min_stock"), "el stock mínimo", allow_zero=True, required=False),
        "max_stock": to_float(f.get("max_stock"), "el stock máximo", allow_zero=True, required=False),
        "unit_cost": to_float(f.get("unit_cost"), "el costo unitario", allow_zero=True, required=False),
        "location_id": to_int(f.get("location_id")),
    }
    if not data["code"] or not data["description"]:
        raise UserError("El código y la descripción son obligatorios.")
    if data["category"] not in FAMILIES:
        raise UserError("Selecciona la familia del artículo.")
    if data["max_stock"] and data["max_stock"] < data["min_stock"]:
        raise UserError("El stock máximo no puede ser menor que el mínimo.")
    if not data["location_id"]:
        raise UserError("Asigna la ubicación fija del artículo según el layout del almacén.")
    get_location(c, data["location_id"])
    return data


@app.route("/articulos", methods=["GET", "POST"])
@login_required
def products():
    if request.method == "POST":
        if g.user["role"] not in MANAGE:
            flash("Solo el jefe de almacén o el administrador pueden crear artículos.", "error")
            return redirect(url_for("products"))
        try:
            with db() as c:
                d = read_product_form(c)
                try:
                    cur = c.execute("""INSERT INTO products(code,barcode,description,category,brand,model,unit,
                                       min_stock,max_stock,unit_cost,location_id,notes,stock,active,created_at,updated_at)
                                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,1,?,?)""",
                                    (d["code"], d["barcode"], d["description"], d["category"], d["brand"], d["model"],
                                     d["unit"], d["min_stock"], d["max_stock"], d["unit_cost"],
                                     d["location_id"], d["notes"], now(), now()))
                except sqlite3.IntegrityError:
                    raise UserError("El código interno o el código de barras ya existe.")
                audit(c, "CREAR", "Artículos", d["code"],
                      f"{d['description']} · {d['category']} · mín {fnum(d['min_stock'])} · máx {fnum(d['max_stock'])}")
            flash(f"Artículo {d['code']} creado. Su stock inicial es 0: regístralo con una entrada.", "success")
            return redirect(url_for("products"))
        except UserError as e:
            flash(str(e), "error")
    q, fam, show = clean(request.args.get("q")), request.args.get("family", ""), request.args.get("show", "active")
    sql = """SELECT p.*,l.code loc FROM products p LEFT JOIN locations l ON l.id=p.location_id WHERE 1=1"""
    args = []
    if show != "all":
        sql += " AND p.active=" + ("0" if show == "inactive" else "1")
    if q:
        sql += " AND (p.code LIKE ? OR p.description LIKE ? OR p.barcode LIKE ? OR p.brand LIKE ? OR p.model LIKE ?)"
        args += [f"%{q}%"] * 5
    if fam:
        sql += " AND COALESCE(p.category,'')=?"
        args.append("" if fam == "Sin familia" else fam)
    with db() as c:
        rows = c.execute(sql + " ORDER BY p.category, p.description", args).fetchall()
        locs = active_locations(c)
    return render_template("products.html", products=rows, locations=locs, q=q, family=fam, show=show)


@app.route("/articulos/<int:pid>", methods=["GET", "POST"])
@login_required
def product_edit(pid):
    with db() as c:
        p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        abort(404)
    if request.method == "POST":
        if g.user["role"] not in MANAGE:
            flash("Solo el jefe de almacén o el administrador pueden editar artículos.", "error")
            return redirect(url_for("product_edit", pid=pid))
        action = request.form.get("action", "save")
        try:
            with db() as c:
                if action in ("deactivate", "activate"):
                    if action == "deactivate" and (p["stock"] or 0) > EPS:
                        raise UserError("No se puede desactivar un artículo con stock. Primero regulariza su saldo.")
                    c.execute("UPDATE products SET active=?, updated_at=? WHERE id=?",
                              (0 if action == "deactivate" else 1, now(), pid))
                    audit(c, "DESACTIVAR" if action == "deactivate" else "REACTIVAR", "Artículos", p["code"])
                    flash("Artículo " + ("desactivado." if action == "deactivate" else "reactivado."), "success")
                else:
                    d = read_product_form(c)
                    changes = []
                    for key, label in PRODUCT_FIELDS:
                        old, new = p[key], d[key]
                        if isinstance(new, float) or key in ("min_stock", "max_stock", "unit_cost"):
                            same = abs(float(old or 0) - float(new or 0)) < EPS
                        else:
                            same = (old or "") == (new or "")
                        if not same:
                            if key == "location_id":
                                old_c = c.execute("SELECT code FROM locations WHERE id=?", (old,)).fetchone() if old else None
                                new_c = c.execute("SELECT code FROM locations WHERE id=?", (new,)).fetchone() if new else None
                                old, new = (old_c["code"] if old_c else "—"), (new_c["code"] if new_c else "—")
                            if key in ("min_stock", "max_stock", "unit_cost"):
                                old, new = fnum(old or 0), fnum(new or 0)
                            changes.append(f"{label}: {old if old not in (None, '') else '—'} → {new if new not in (None, '') else '—'}")
                    if not changes:
                        flash("No hubo cambios.", "info")
                        return redirect(url_for("product_edit", pid=pid))
                    try:
                        c.execute("""UPDATE products SET code=?,barcode=?,description=?,category=?,brand=?,model=?,unit=?,
                                     min_stock=?,max_stock=?,unit_cost=?,location_id=?,notes=?,updated_at=?
                                     WHERE id=?""",
                                  (d["code"], d["barcode"], d["description"], d["category"], d["brand"], d["model"],
                                   d["unit"], d["min_stock"], d["max_stock"], d["unit_cost"],
                                   d["location_id"], d["notes"], now(), pid))
                    except sqlite3.IntegrityError:
                        raise UserError("El código interno o el código de barras ya existe en otro artículo.")
                    audit(c, "EDITAR", "Artículos", d["code"], "; ".join(changes))
                    flash("Artículo actualizado.", "success")
            return redirect(url_for("product_edit", pid=pid))
        except UserError as e:
            flash(str(e), "error")
    with db() as c:
        p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        locs = active_locations(c)
        dist = c.execute("""SELECT l.code,l.description,sl.qty FROM stock_locations sl JOIN locations l ON l.id=sl.location_id
                            WHERE sl.product_id=? AND sl.qty>0 ORDER BY l.code""", (pid,)).fetchall()
        pend = pending_qty(c, p)
        serials = c.execute("""SELECT s.*,l.code loc FROM serials s LEFT JOIN locations l ON l.id=s.location_id
                               WHERE s.product_id=? ORDER BY s.status, s.serial""", (pid,)).fetchall()
        moves = c.execute("""SELECT m.*,l.code loc,t.code toloc FROM movements m LEFT JOIN locations l ON l.id=m.location_id
                             LEFT JOIN locations t ON t.id=m.to_location_id WHERE m.product_id=? ORDER BY m.date DESC, m.id DESC LIMIT 15""",
                          (pid,)).fetchall()
    return render_template("product_edit.html", p=p, locations=locs, dist=dist, pending=pend, serials=serials,
                           moves=moves, status=product_status(p["stock"], p["min_stock"], p["max_stock"]))


# ------------------------------------------------------------- ubicaciones
@app.route("/ubicaciones", methods=["GET", "POST"])
@login_required
def locations():
    if request.method == "POST":
        if g.user["role"] not in MANAGE:
            flash("Solo el jefe de almacén o el administrador pueden gestionar ubicaciones.", "error")
            return redirect(url_for("locations"))
        f = request.form
        action = f.get("action", "create")
        try:
            with db() as c:
                if action == "create":
                    code = clean(f.get("code")).upper()
                    if not code:
                        raise UserError("El código de ubicación es obligatorio.")
                    if f.get("loc_type") not in LOCATION_TYPES:
                        raise UserError("Selecciona el tipo de ubicación.")
                    try:
                        c.execute("INSERT INTO locations(code,description,zone,loc_type,active) VALUES(?,?,?,?,1)",
                                  (code, clean(f.get("description")), clean(f.get("zone")), f.get("loc_type")))
                    except sqlite3.IntegrityError:
                        raise UserError("Ese código de ubicación ya existe.")
                    audit(c, "CREAR", "Ubicaciones", code, f"{f.get('loc_type')} · {clean(f.get('zone'))} · {clean(f.get('description'))}")
                    flash(f"Ubicación {code} creada.", "success")
                else:
                    lid = to_int(f.get("id"))
                    loc = c.execute("SELECT * FROM locations WHERE id=?", (lid,)).fetchone()
                    if not loc:
                        raise UserError("Ubicación no encontrada.")
                    if action == "deactivate":
                        q = c.execute("SELECT COALESCE(SUM(qty),0) n FROM stock_locations WHERE location_id=?", (lid,)).fetchone()["n"]
                        if q > EPS:
                            raise UserError(f"{loc['code']} tiene stock ({fnum(q)}). Trasládalo antes de desactivarla.")
                        c.execute("UPDATE locations SET active=0 WHERE id=?", (lid,))
                        audit(c, "DESACTIVAR", "Ubicaciones", loc["code"])
                        flash(f"Ubicación {loc['code']} desactivada.", "success")
                    elif action == "activate":
                        c.execute("UPDATE locations SET active=1 WHERE id=?", (lid,))
                        audit(c, "REACTIVAR", "Ubicaciones", loc["code"])
                        flash(f"Ubicación {loc['code']} reactivada.", "success")
                    elif action == "edit":
                        new = (clean(f.get("description")), clean(f.get("zone")), f.get("loc_type"))
                        if new[2] not in LOCATION_TYPES:
                            raise UserError("Selecciona el tipo de ubicación.")
                        c.execute("UPDATE locations SET description=?,zone=?,loc_type=? WHERE id=?", (*new, lid))
                        audit(c, "EDITAR", "Ubicaciones", loc["code"],
                              f"Descripción: {loc['description'] or '—'} → {new[0] or '—'}; Zona: {loc['zone'] or '—'} → {new[1] or '—'}; Tipo: {loc['loc_type']} → {new[2]}")
                        flash(f"Ubicación {loc['code']} actualizada.", "success")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("locations"))
    with db() as c:
        rows = c.execute("""SELECT l.*, COUNT(DISTINCT CASE WHEN sl.qty>0 THEN sl.product_id END) skus,
                            COALESCE(SUM(sl.qty),0) units FROM locations l LEFT JOIN stock_locations sl ON sl.location_id=l.id
                            GROUP BY l.id ORDER BY l.active DESC, l.code""").fetchall()
    return render_template("locations.html", locations=rows)


# ------------------------------------------------------- clientes/proveedores
@app.route("/terceros/<kind>", methods=["GET", "POST"])
@login_required
def parties(kind):
    kind = kind.upper()
    if kind not in ("CLIENTE", "PROVEEDOR"):
        abort(404)
    if request.method == "POST":
        if g.user["role"] not in OPERATE:
            flash("Tu perfil es solo de consulta.", "error")
            return redirect(url_for("parties", kind=kind))
        f = request.form
        try:
            name = clean(f.get("name"))
            if not name:
                raise UserError("La razón social o nombre es obligatorio.")
            with db() as c:
                try:
                    c.execute("""INSERT INTO counterparties(kind,name,tax_id,contact,phone,email,address,active)
                                 VALUES(?,?,?,?,?,?,?,1)""",
                              (kind, name, clean(f.get("tax_id")), clean(f.get("contact")), clean(f.get("phone")),
                               clean(f.get("email")), clean(f.get("address"))))
                except sqlite3.IntegrityError:
                    raise UserError("Ese nombre ya está registrado.")
                audit(c, "CREAR", "Clientes" if kind == "CLIENTE" else "Proveedores", name, f"RUC {clean(f.get('tax_id')) or '—'}")
            flash(f"{kind.title()} registrado.", "success")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("parties", kind=kind))
    with db() as c:
        rows = c.execute("SELECT * FROM counterparties WHERE kind=? ORDER BY name", (kind,)).fetchall()
    return render_template("parties.html", kind=kind, parties=rows)


# ---------------------------------------------------------------- entradas
@app.route("/entrada", methods=["GET", "POST"])
@roles(*OPERATE)
def entry():
    if request.method == "POST":
        f = request.form
        try:
            with db() as c:
                p = get_product(c, to_int(f.get("product_id")))
                qty = to_float(f.get("qty"), "la cantidad")
                mode = f.get("assign_mode", "now")
                loc = get_location(c, to_int(f.get("location_id"))) if mode == "now" else None
                serials = [s.strip() for s in f.get("serials", "").replace(",", "\n").splitlines() if s.strip()]
                if serials:
                    if len(set(serials)) != len(serials):
                        raise UserError("Hay números de serie repetidos en el registro.")
                    if abs(len(serials) - qty) > EPS:
                        raise UserError(f"Registraste {len(serials)} series para {fnum(qty)} unidades. Deben coincidir.")
                    dup = [s for s in serials if c.execute(
                        "SELECT 1 FROM serials WHERE product_id=? AND serial=? AND status='DISPONIBLE'", (p["id"], s)).fetchone()]
                    if dup:
                        raise UserError("Estas series ya están en stock: " + ", ".join(dup[:5]))
                before = float(p["stock"] or 0)
                after = before + qty
                mid = add_movement(c, "ENTRADA", p, qty, before, after, reference=clean(f.get("reference")),
                                   counterparty=clean(f.get("counterparty")), responsible=clean(f.get("responsible")),
                                   notes=clean(f.get("notes")), location_id=loc["id"] if loc else None)
                c.execute("UPDATE products SET stock=?, updated_at=? WHERE id=?", (after, now(), p["id"]))
                if loc:
                    put_loc(c, p["id"], loc["id"], qty)
                for s in serials:
                    c.execute("""INSERT INTO serials(product_id,serial,status,location_id,source,movement_in,created_at)
                                 VALUES(?,?,'DISPONIBLE',?,'REAL',?,?)""", (p["id"], s, loc["id"] if loc else None, mid, now()))
                audit(c, "ENTRADA", "Movimientos", f"MOV-{mid:06d} · {p['code']}",
                      f"Cantidad {fnum(qty)} {p['unit']}; stock {fnum(before)} → {fnum(after)}; "
                      f"ubicación {loc['code'] if loc else 'PENDIENTE DE UBICAR'}; doc {clean(f.get('reference')) or '—'}; "
                      f"proveedor {clean(f.get('counterparty')) or '—'}; series {len(serials)}")
            flash(f"Entrada MOV-{mid:06d} registrada: {fnum(qty)} {p['unit']} de {p['code']}. Stock total: {fnum(after)}.", "success")
            if not loc:
                flash("La mercadería quedó PENDIENTE DE UBICAR. Asígnala desde «Ubicar pendientes».", "warning")
            elif p["location_id"] and loc["id"] != p["location_id"]:
                flash(f"Atención: {p['code']} se guardó en {loc['code']}, distinta de su ubicación fija del layout.", "warning")
            if p["max_stock"] and after > p["max_stock"] + EPS:
                flash(f"Alerta: {p['code']} supera su stock máximo ({fnum(p['max_stock'])}).", "warning")
            return redirect(url_for("entry"))
        except UserError as e:
            flash(str(e), "error")
    with db() as c:
        data = catalog(c)
        locs = active_locations(c)
        parties = c.execute("SELECT name FROM counterparties WHERE kind='PROVEEDOR' AND active=1 ORDER BY name").fetchall()
    return render_template("entry.html", catalog=data, locations=locs, parties=parties, form=request.form)


# ----------------------------------------------------------------- salidas
@app.route("/salida", methods=["GET", "POST"])
@roles(*OPERATE)
def exit_():
    if request.method == "POST":
        f = request.form
        try:
            with db() as c:
                p = get_product(c, to_int(f.get("product_id")))
                qty = to_float(f.get("qty"), "la cantidad")
                if not clean(f.get("counterparty")):
                    raise UserError("Indica el cliente o destino de la salida.")
                origin = f.get("origin", "")
                loc = None
                if origin == "PEND":
                    pend = pending_qty(c, p)
                    if qty > pend + EPS:
                        raise UserError(f"Solo hay {fnum(pend)} {p['unit']} pendientes de ubicar.")
                else:
                    loc = get_location(c, to_int(origin))
                    take_loc(c, p["id"], loc["id"], qty, loc["code"])
                serials = [s.strip() for s in f.get("serials", "").replace(",", "\n").splitlines() if s.strip()]
                if len(serials) > qty + EPS:
                    raise UserError("Indicaste más series que unidades despachadas.")
                for s in serials:
                    if not c.execute("SELECT 1 FROM serials WHERE product_id=? AND serial=? AND status='DISPONIBLE'",
                                     (p["id"], s)).fetchone():
                        raise UserError(f"La serie {s} no está disponible para {p['code']}.")
                before = float(p["stock"] or 0)
                after = before - qty
                if after < -EPS:
                    raise UserError(f"Stock insuficiente. Disponible: {fnum(before)} {p['unit']}.")
                mid = add_movement(c, "SALIDA", p, qty, before, after, reference=clean(f.get("reference")),
                                   counterparty=clean(f.get("counterparty")), responsible=clean(f.get("responsible")),
                                   receiver=clean(f.get("receiver")), notes=clean(f.get("notes")),
                                   location_id=loc["id"] if loc else None)
                c.execute("UPDATE products SET stock=?, updated_at=? WHERE id=?", (after, now(), p["id"]))
                for s in serials:
                    c.execute("""UPDATE serials SET status='DESPACHADO', movement_out=?, location_id=NULL
                                 WHERE id=(SELECT id FROM serials WHERE product_id=? AND serial=? AND status='DISPONIBLE' LIMIT 1)""",
                              (mid, p["id"], s))
                audit(c, "SALIDA", "Movimientos", f"MOV-{mid:06d} · {p['code']}",
                      f"Cantidad {fnum(qty)} {p['unit']}; stock {fnum(before)} → {fnum(after)}; "
                      f"origen {loc['code'] if loc else 'PENDIENTE DE UBICAR'}; doc {clean(f.get('reference')) or '—'}; "
                      f"cliente {clean(f.get('counterparty'))}; recibe {clean(f.get('receiver')) or '—'}; series {len(serials)}")
            flash(f"Salida MOV-{mid:06d} registrada: {fnum(qty)} {p['unit']} de {p['code']}. Stock total: {fnum(after)}.", "success")
            if p["min_stock"] and after <= p["min_stock"] + EPS:
                flash(f"Alerta: {p['code']} quedó en o bajo su stock mínimo ({fnum(p['min_stock'])}). Evalúa reponer.", "warning")
            return redirect(url_for("exit_"))
        except UserError as e:
            flash(str(e), "error")
    with db() as c:
        data = catalog(c)
        parties = c.execute("SELECT name FROM counterparties WHERE kind='CLIENTE' AND active=1 ORDER BY name").fetchall()
        serials = {}
        for s in c.execute("SELECT product_id, serial FROM serials WHERE status='DISPONIBLE' AND serial<>'' ORDER BY serial"):
            serials.setdefault(s["product_id"], []).append(s["serial"])
    return render_template("exit.html", catalog=data, parties=parties, serials=serials, form=request.form)


# ------------------------------------------------------- ubicar pendientes
@app.route("/ubicar", methods=["GET", "POST"])
@roles(*OPERATE)
def putaway():
    if request.method == "POST":
        f = request.form
        try:
            with db() as c:
                p = get_product(c, to_int(f.get("product_id")))
                loc = get_location(c, to_int(f.get("location_id")))
                qty = to_float(f.get("qty"), "la cantidad")
                pend = pending_qty(c, p)
                if qty > pend + EPS:
                    raise UserError(f"Solo hay {fnum(pend)} {p['unit']} pendientes de ubicar para {p['code']}.")
                put_loc(c, p["id"], loc["id"], qty)
                stock = float(p["stock"] or 0)
                mid = add_movement(c, "UBICACION", p, qty, stock, stock, notes="Asignación de ubicación de mercadería recibida",
                                   to_location_id=loc["id"])
                c.execute("""UPDATE serials SET location_id=? WHERE id IN (SELECT id FROM serials WHERE product_id=?
                             AND status='DISPONIBLE' AND location_id IS NULL LIMIT ?)""", (loc["id"], p["id"], int(qty)))
                audit(c, "UBICAR", "Movimientos", f"MOV-{mid:06d} · {p['code']}",
                      f"{fnum(qty)} {p['unit']} asignados a {loc['code']}; quedan {fnum(pend - qty)} pendientes")
            flash(f"{fnum(qty)} {p['unit']} de {p['code']} ubicados en {loc['code']}.", "success")
            if p["location_id"] and loc["id"] != p["location_id"]:
                flash(f"Atención: {loc['code']} no es la ubicación fija de {p['code']}.", "warning")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("putaway"))
    with db() as c:
        rows = [x for x in catalog(c) if x["pending"] > EPS]
        locs = active_locations(c)
    return render_template("putaway.html", rows=rows, locations=locs)


# ---------------------------------------------------------------- traslados
@app.route("/traslados", methods=["GET", "POST"])
@roles(*OPERATE)
def transfers():
    if request.method == "POST":
        f = request.form
        try:
            with db() as c:
                p = get_product(c, to_int(f.get("product_id")))
                src = get_location(c, to_int(f.get("from_location")))
                dst = get_location(c, to_int(f.get("to_location")))
                if src["id"] == dst["id"]:
                    raise UserError("El origen y el destino deben ser distintos.")
                qty = to_float(f.get("qty"), "la cantidad")
                take_loc(c, p["id"], src["id"], qty, src["code"])
                put_loc(c, p["id"], dst["id"], qty)
                stock = float(p["stock"] or 0)
                mid = add_movement(c, "TRASLADO", p, qty, stock, stock, notes=clean(f.get("notes")) or "Traslado interno",
                                   location_id=src["id"], to_location_id=dst["id"])
                c.execute("""UPDATE serials SET location_id=? WHERE id IN (SELECT id FROM serials WHERE product_id=?
                             AND status='DISPONIBLE' AND location_id=? LIMIT ?)""", (dst["id"], p["id"], src["id"], int(qty)))
                audit(c, "TRASLADO", "Movimientos", f"MOV-{mid:06d} · {p['code']}",
                      f"{fnum(qty)} {p['unit']} de {src['code']} a {dst['code']}")
            flash(f"Traslado registrado: {fnum(qty)} {p['unit']} de {src['code']} a {dst['code']}.", "success")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("transfers"))
    with db() as c:
        data = catalog(c)
        locs = active_locations(c)
        recent = c.execute("""SELECT m.*,p.code,p.description,p.unit,l.code loc,t.code toloc FROM movements m
                              JOIN products p ON p.id=m.product_id LEFT JOIN locations l ON l.id=m.location_id
                              LEFT JOIN locations t ON t.id=m.to_location_id WHERE m.kind='TRASLADO'
                              ORDER BY m.date DESC, m.id DESC LIMIT 20""").fetchall()
    return render_template("transfers.html", catalog=data, locations=locs, recent=recent)


# ------------------------------------------------------------------ ajustes
@app.route("/ajustes", methods=["GET", "POST"])
@roles(*MANAGE)
def adjust():
    if request.method == "POST":
        f = request.form
        try:
            with db() as c:
                p = get_product(c, to_int(f.get("product_id")))
                counted = to_float(f.get("counted"), "la cantidad contada", allow_zero=True)
                reason = clean(f.get("reason"))
                if len(reason) < 5:
                    raise UserError("Describe el motivo del ajuste (mínimo 5 caracteres).")
                place = f.get("place", "")
                if place == "PEND":
                    loc, current = None, pending_qty(c, p)
                else:
                    loc = get_location(c, to_int(place))
                    current = loc_qty(c, p["id"], loc["id"])
                delta = counted - current
                before = float(p["stock"] or 0)
                after = before + delta
                if after < -EPS:
                    raise UserError("El ajuste dejaría el stock total en negativo.")
                where = loc["code"] if loc else "pendiente de ubicar"
                if abs(delta) < EPS:
                    audit(c, "CONTEO SIN DIFERENCIA", "Ajustes", p["code"], f"{where}: contado {fnum(counted)} = sistema")
                    flash("No hay diferencia entre lo contado y el sistema. Se registró la verificación.", "info")
                    return redirect(url_for("adjust"))
                if loc:
                    if delta > 0:
                        put_loc(c, p["id"], loc["id"], delta)
                    else:
                        take_loc(c, p["id"], loc["id"], -delta, loc["code"])
                c.execute("UPDATE products SET stock=?, updated_at=? WHERE id=?", (after, now(), p["id"]))
                c.execute("INSERT INTO adjustments(date,product_id,old_stock,new_stock,reason,responsible) VALUES(?,?,?,?,?,?)",
                          (now(), p["id"], before, after, f"[{where}] {reason}", g.user["username"]))
                mid = add_movement(c, "AJUSTE", p, abs(delta), before, after, reference="INVENTARIO FÍSICO",
                                   notes=f"{'+' if delta > 0 else '−'}{fnum(abs(delta))} en {where}: {reason}",
                                   location_id=loc["id"] if loc else None)
                audit(c, "AJUSTE", "Ajustes", f"MOV-{mid:06d} · {p['code']}",
                      f"{where}: sistema {fnum(current)} → contado {fnum(counted)} ({'+' if delta > 0 else '−'}{fnum(abs(delta))}); "
                      f"stock total {fnum(before)} → {fnum(after)}; motivo: {reason}")
            flash(f"Ajuste registrado en {p['code']} ({'+' if delta > 0 else '−'}{fnum(abs(delta))}). Stock total: {fnum(after)}.", "success")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("adjust"))
    with db() as c:
        data = catalog(c)
        locs = active_locations(c)
        adj = c.execute("""SELECT a.*,p.code,p.description,p.unit FROM adjustments a JOIN products p ON p.id=a.product_id
                           ORDER BY a.date DESC, a.id DESC LIMIT 25""").fetchall()
    return render_template("adjust.html", catalog=data, adjustments=adj, locations=locs)


# ---------------------------------------------------------- reporte de saldos
def balances_query(args):
    q, fam, lid = clean(args.get("q")), args.get("family", ""), to_int(args.get("location"))
    status, view = args.get("status", ""), args.get("view", "articulo")
    with db() as c:
        prods = c.execute("""SELECT p.*, l.code defloc FROM products p LEFT JOIN locations l ON l.id=p.location_id
                             WHERE p.active=1 ORDER BY p.category, p.code""").fetchall()
        dist = {}
        for r in c.execute("""SELECT sl.product_id, sl.location_id, sl.qty, l.code, l.zone, l.loc_type FROM stock_locations sl
                              JOIN locations l ON l.id=sl.location_id WHERE sl.qty>0 ORDER BY l.code"""):
            dist.setdefault(r["product_id"], []).append(r)
        loc = c.execute("SELECT * FROM locations WHERE id=?", (lid,)).fetchone() if lid else None
    rows = []
    for p in prods:
        if q and not any(q.lower() in (p[k] or "").lower() for k in ("code", "description", "barcode", "brand", "model")):
            continue
        if fam and (p["category"] or "Sin familia") != fam:
            continue
        pl = dist.get(p["id"], [])
        located = sum(x["qty"] for x in pl)
        pend = max((p["stock"] or 0) - located, 0)
        st = product_status(p["stock"], p["min_stock"], p["max_stock"])
        outside = [x for x in pl if p["location_id"] and x["location_id"] != p["location_id"]]
        if status == "pendiente" and pend <= EPS:
            continue
        if status == "fuera" and not outside:
            continue
        if status and status not in ("pendiente", "fuera") and st != status:
            continue
        if view == "ubicacion":
            places = [(x["code"], x["zone"] or "", x["loc_type"] or "", x["qty"], x["location_id"]) for x in pl]
            if pend > EPS:
                places.append(("SIN UBICAR", "Pendiente", "—", pend, None))
            for code, zone, ltype, qty, plid in places:
                if lid and plid != lid:
                    continue
                rows.append({"loc": code, "zone": zone, "ltype": ltype, "p": p, "qty": qty, "status": st,
                             "value": qty * (p["unit_cost"] or 0),
                             "fixed": plid is not None and plid == p["location_id"], "defloc": p["defloc"] or "—"})
        else:
            if lid and not any(x["location_id"] == lid for x in pl):
                continue
            rows.append({"p": p, "located": located, "pending": pend, "status": st, "outside": outside,
                         "value": (p["stock"] or 0) * (p["unit_cost"] or 0),
                         "places": ", ".join(f"{x['code']}: {fnum(x['qty'])}" for x in pl) or "—"})
    if view == "ubicacion":
        rows.sort(key=lambda r: (r["loc"] == "SIN UBICAR", r["loc"], r["p"]["code"]))
    filters = describe_filters([("Búsqueda", q), ("Familia", fam), ("Ubicación", loc["code"] if loc else ""),
                                ("Estado", {"pendiente": "Pendiente de ubicar", "fuera": "Fuera de su ubicación fija"}.get(status, status)),
                                ("Vista", "por ubicación" if view == "ubicacion" else "por artículo")])
    return rows, view, filters


@app.route("/reportes/saldos")
@login_required
def balances():
    rows, view, filters = balances_query(request.args)
    fmt = request.args.get("export")
    if fmt in ("xlsx", "csv"):
        if view == "ubicacion":
            headers = ["Ubicación", "Zona", "Tipo", "Código", "Descripción", "Familia", "Unidad", "Cantidad",
                       "Costo unit. (S/)", "Valor (S/)", "Estado del artículo", "Ubicación fija", "¿En su ubicación fija?"]
            data = [[r["loc"], r["zone"], r["ltype"], r["p"]["code"], r["p"]["description"], r["p"]["category"],
                     r["p"]["unit"], r["qty"], r["p"]["unit_cost"], round(r["value"], 2), r["status"], r["defloc"],
                     "Sí" if r["fixed"] else "No"] for r in rows]
        else:
            headers = ["Código", "Descripción", "Familia", "Marca", "Modelo", "Ubicación fija", "Unidad", "Stock total",
                       "Ubicado", "Pendiente de ubicar", "Stock mín.", "Stock máx.", "Estado", "Costo unit. (S/)",
                       "Valor (S/)", "Ubicaciones"]
            data = [[r["p"]["code"], r["p"]["description"], r["p"]["category"], r["p"]["brand"], r["p"]["model"],
                     r["p"]["defloc"], r["p"]["unit"], r["p"]["stock"], r["located"], r["pending"], r["p"]["min_stock"],
                     r["p"]["max_stock"], r["status"], r["p"]["unit_cost"], round(r["value"], 2), r["places"]] for r in rows]
        return export_response(fmt, "Reporte de saldos", headers, data, "IMG_Saldos", filters)
    with db() as c:
        locs = c.execute("SELECT id,code FROM locations ORDER BY code").fetchall()
    totals = {"units": sum((r["qty"] if view == "ubicacion" else r["p"]["stock"]) or 0 for r in rows),
              "value": sum(r["value"] for r in rows), "count": len(rows)}
    return render_template("balances.html", rows=rows, view=view, locations=locs, args=request.args, totals=totals,
                           filters=filters)


# ------------------------------------------------------------------ alertas
@app.route("/alertas")
@login_required
def alerts():
    with db() as c:
        prods = c.execute("""SELECT p.*, l.code defloc FROM products p LEFT JOIN locations l ON l.id=p.location_id
                             WHERE p.active=1 ORDER BY p.category, p.code""").fetchall()
        located = {r["product_id"]: r["q"] for r in c.execute(
            "SELECT product_id, SUM(qty) q FROM stock_locations GROUP BY product_id")}
    low, high, out, pend, nolimits = [], [], [], [], []
    for p in prods:
        stock, mn, mx = p["stock"] or 0, p["min_stock"] or 0, p["max_stock"] or 0
        if mn > 0 and stock <= mn + EPS:
            target = mx if mx > 0 else mn * 2
            (out if stock <= EPS else low).append({"p": p, "suggest": max(target - stock, 0)})
        if mx > 0 and stock > mx + EPS:
            high.append({"p": p, "excess": stock - mx})
        pq = stock - located.get(p["id"], 0)
        if pq > EPS:
            pend.append({"p": p, "pending": pq})
        if mn <= 0 and mx <= 0:
            nolimits.append(p)
    fmt = request.args.get("export")
    if fmt in ("xlsx", "csv"):
        headers = ["Tipo de alerta", "Código", "Descripción", "Familia", "Unidad", "Stock", "Mínimo", "Máximo", "Acción sugerida"]
        data = ([["Sin stock", a["p"]["code"], a["p"]["description"], a["p"]["category"], a["p"]["unit"], a["p"]["stock"],
                  a["p"]["min_stock"], a["p"]["max_stock"], f"Reponer {fnum(a['suggest'])}"] for a in out]
                + [["Bajo mínimo", a["p"]["code"], a["p"]["description"], a["p"]["category"], a["p"]["unit"], a["p"]["stock"],
                    a["p"]["min_stock"], a["p"]["max_stock"], f"Reponer {fnum(a['suggest'])}"] for a in low]
                + [["Sobre máximo", a["p"]["code"], a["p"]["description"], a["p"]["category"], a["p"]["unit"], a["p"]["stock"],
                    a["p"]["min_stock"], a["p"]["max_stock"], f"Exceso de {fnum(a['excess'])}; no comprar"] for a in high]
                + [["Pendiente de ubicar", a["p"]["code"], a["p"]["description"], a["p"]["category"], a["p"]["unit"],
                    a["p"]["stock"], a["p"]["min_stock"], a["p"]["max_stock"], f"Ubicar {fnum(a['pending'])}"] for a in pend])
        return export_response(fmt, "Alertas de stock", headers, data, "IMG_Alertas")
    return render_template("alerts.html", low=low, high=high, out=out, pend=pend, nolimits=nolimits)


# ------------------------------------------------------------------- kardex
@app.route("/kardex")
@login_required
def kardex():
    a = request.args
    q, kind, user = clean(a.get("q")), a.get("kind", ""), a.get("user", "")
    d1, d2, fam = a.get("from", ""), a.get("to", ""), a.get("family", "")
    sql = """SELECT m.*,p.code,p.description,p.unit,p.category,l.code loc,t.code toloc FROM movements m
             JOIN products p ON p.id=m.product_id LEFT JOIN locations l ON l.id=m.location_id
             LEFT JOIN locations t ON t.id=m.to_location_id WHERE 1=1"""
    args = []
    if q:
        sql += " AND (p.code LIKE ? OR p.description LIKE ? OR m.reference LIKE ? OR m.counterparty LIKE ?)"
        args += [f"%{q}%"] * 4
    if kind:
        sql += " AND m.kind=?"
        args.append(kind)
    if user:
        sql += " AND m.user=?"
        args.append(user)
    if fam:
        sql += " AND p.category=?"
        args.append(fam)
    if d1:
        sql += " AND m.date>=?"
        args.append(d1)
    if d2:
        sql += " AND m.date<=?"
        args.append(d2 + " 23:59:59")
    limit = 5000 if a.get("export") else 500
    with db() as c:
        rows = c.execute(sql + f" ORDER BY m.date DESC, m.id DESC LIMIT {limit}", args).fetchall()
        users = c.execute("SELECT username, full_name FROM users ORDER BY username").fetchall()
    filters = describe_filters([("Búsqueda", q), ("Tipo", KINDS.get(kind, "")), ("Usuario", user), ("Familia", fam),
                                ("Desde", d1), ("Hasta", d2)])
    if a.get("export") in ("xlsx", "csv"):
        headers = ["N° movimiento", "Fecha y hora", "Tipo", "Código", "Descripción", "Familia", "Cantidad", "Unidad",
                   "Origen", "Destino", "Stock anterior", "Stock posterior", "Documento", "Proveedor / Cliente",
                   "Responsable", "Recibe", "Registrado por", "Observaciones"]
        data = [[f"MOV-{r['id']:06d}", r["date"], KINDS.get(r["kind"], r["kind"]), r["code"], r["description"],
                 r["category"], r["qty"], r["unit"], r["loc"] or ("Pendiente" if r["kind"] == "UBICACION" else ""),
                 r["toloc"] or (r["loc"] if r["kind"] == "ENTRADA" else ""), r["stock_before"], r["stock_after"],
                 r["reference"], r["counterparty"], r["responsible"], r["receiver"], r["user"], r["notes"]] for r in rows]
        return export_response(a["export"], "Kardex de movimientos", headers, data, "IMG_Kardex", filters)
    return render_template("kardex.html", movements=rows, users=users, args=a, filters=filters)


# ---------------------------------------------------------------- auditoria
@app.route("/auditoria")
@roles(*MANAGE)
def audit_report():
    a = request.args
    user, action, module = a.get("user", ""), a.get("action", ""), a.get("module", "")
    d1, d2, q = a.get("from", ""), a.get("to", ""), clean(a.get("q"))
    sql = "SELECT * FROM audit_log WHERE 1=1"
    args = []
    for col, val in (("username", user), ("action", action), ("module", module)):
        if val:
            sql += f" AND {col}=?"
            args.append(val)
    if d1:
        sql += " AND ts>=?"
        args.append(d1)
    if d2:
        sql += " AND ts<=?"
        args.append(d2 + " 23:59:59")
    if q:
        sql += " AND (ref LIKE ? OR detail LIKE ?)"
        args += [f"%{q}%"] * 2
    limit = 20000 if a.get("export") else 1000
    with db() as c:
        rows = c.execute(sql + f" ORDER BY ts DESC, id DESC LIMIT {limit}", args).fetchall()
        users = [r["username"] for r in c.execute("SELECT DISTINCT username FROM audit_log WHERE username<>'' ORDER BY username")]
        actions = [r["action"] for r in c.execute("SELECT DISTINCT action FROM audit_log ORDER BY action")]
        modules = [r["module"] for r in c.execute("SELECT DISTINCT module FROM audit_log ORDER BY module")]
    filters = describe_filters([("Usuario", user), ("Acción", action), ("Módulo", module), ("Desde", d1),
                                ("Hasta", d2), ("Texto", q)])
    if a.get("export") in ("xlsx", "csv"):
        headers = ["Fecha y hora", "Usuario", "Nombre", "Rol", "Acción", "Módulo", "Registro", "Detalle", "Equipo (IP)"]
        data = [[r["ts"], r["username"], r["full_name"], ROLES.get(r["role"], r["role"]), r["action"], r["module"],
                 r["ref"], r["detail"], r["ip"]] for r in rows]
        return export_response(a["export"], "Reporte de auditoría", headers, data, "IMG_Auditoria", filters)
    return render_template("audit.html", rows=rows, users=users, actions=actions, modules=modules, args=a, filters=filters)


# ----------------------------------------------------------------- usuarios
@app.route("/usuarios", methods=["GET", "POST"])
@roles(*ADMIN)
def users():
    if request.method == "POST":
        f = request.form
        action = f.get("action", "create")
        try:
            with db() as c:
                if action == "create":
                    username = clean(f.get("username")).lower()
                    full_name = clean(f.get("full_name"))
                    role = f.get("role")
                    pwd = f.get("password", "")
                    if not username or not full_name:
                        raise UserError("Usuario y nombre completo son obligatorios.")
                    if not username.replace(".", "").replace("_", "").isalnum():
                        raise UserError("El usuario solo puede tener letras, números, punto o guion bajo.")
                    if role not in ROLES:
                        raise UserError("Selecciona un rol.")
                    if len(pwd) < 8:
                        raise UserError("La contraseña temporal debe tener al menos 8 caracteres.")
                    try:
                        c.execute("""INSERT INTO users(username,password,password_hash,role,full_name,active,must_change,created_at)
                                     VALUES(?,'',?,?,?,1,1,?)""", (username, generate_password_hash(pwd), role, full_name, now()))
                    except sqlite3.IntegrityError:
                        raise UserError("Ese usuario ya existe.")
                    audit(c, "CREAR", "Usuarios", username, f"{full_name} · {ROLES[role]}")
                    flash(f"Usuario {username} creado. Deberá cambiar su contraseña al ingresar.", "success")
                else:
                    uid = to_int(f.get("id"))
                    u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                    if not u:
                        raise UserError("Usuario no encontrado.")
                    admins = c.execute("SELECT COUNT(*) n FROM users WHERE role='ADMIN' AND active=1").fetchone()["n"]
                    if action == "role":
                        role = f.get("role")
                        if role not in ROLES:
                            raise UserError("Rol no válido.")
                        if u["role"] == "ADMIN" and role != "ADMIN" and admins <= 1:
                            raise UserError("Debe quedar al menos un administrador activo.")
                        c.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
                        audit(c, "CAMBIAR ROL", "Usuarios", u["username"], f"{ROLES.get(u['role'])} → {ROLES[role]}")
                        flash(f"Rol de {u['username']} actualizado.", "success")
                    elif action == "toggle":
                        if u["id"] == g.user["id"]:
                            raise UserError("No puedes desactivar tu propio usuario.")
                        if u["active"] and u["role"] == "ADMIN" and admins <= 1:
                            raise UserError("Debe quedar al menos un administrador activo.")
                        c.execute("UPDATE users SET active=? WHERE id=?", (0 if u["active"] else 1, uid))
                        audit(c, "DESACTIVAR" if u["active"] else "REACTIVAR", "Usuarios", u["username"])
                        flash(f"Usuario {u['username']} {'desactivado' if u['active'] else 'reactivado'}.", "success")
                    elif action == "reset":
                        pwd = f.get("password", "")
                        if len(pwd) < 8:
                            raise UserError("La contraseña temporal debe tener al menos 8 caracteres.")
                        c.execute("UPDATE users SET password_hash=?, must_change=1 WHERE id=?", (generate_password_hash(pwd), uid))
                        audit(c, "RESTABLECER CONTRASEÑA", "Usuarios", u["username"])
                        flash(f"Contraseña de {u['username']} restablecida. Deberá cambiarla al ingresar.", "success")
        except UserError as e:
            flash(str(e), "error")
        return redirect(url_for("users"))
    with db() as c:
        rows = c.execute("SELECT * FROM users ORDER BY active DESC, username").fetchall()
    return render_template("users.html", users=rows)


# --------------------------------------------------------------- otros
@app.route("/importar")
@roles(*MANAGE)
def import_inventory():
    return render_template("import_inventory.html")


@app.route("/respaldo")
@roles(*ADMIN)
def download_backup():
    path = backup_db("manual")
    with db() as c:
        audit(c, "RESPALDO", "Sistema", os.path.basename(path), "Descarga manual de la base de datos")
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))


# Compatibilidad con enlaces de la version anterior
@app.route("/movement/<kind>")
def legacy_movement(kind):
    return redirect(url_for("entry" if kind.upper() == "ENTRADA" else "exit_"))


@app.route("/inventory")
@app.route("/stock-locations")
def legacy_inventory():
    return redirect(url_for("balances"))


def open_browser(url):
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    init_db()
    backup_db("auto")
    host = os.environ.get("WMS_HOST", "127.0.0.1")
    port = int(os.environ.get("WMS_PORT", "5000"))
    url = f"http://127.0.0.1:{port}"
    print("=" * 60)
    print(f"  WMS {COMPANY} v{VERSION}")
    print(f"  Sistema activo en: {url}")
    print("  No cierres esta ventana mientras uses el sistema.")
    print("=" * 60)
    if os.environ.get("WMS_NO_BROWSER") != "1":
        threading.Timer(1.5, open_browser, args=(url,)).start()
    try:
        from waitress import serve  # opcional, servidor de produccion
        serve(app, host=host, port=port)
    except ImportError:
        app.run(host=host, port=port, debug=False)
