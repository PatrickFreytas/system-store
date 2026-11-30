from flask import Flask, render_template, request, redirect, url_for, flash, Response, session
import sqlite3, os, csv, io
from datetime import datetime
from functools import wraps

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(APP_DIR, "wms_img.db")
app = Flask(__name__)
app.secret_key = os.environ.get("WMS_SECRET", "cambiar-esta-clave-en-produccion")

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, role TEXT);
        CREATE TABLE IF NOT EXISTS locations(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, description TEXT);
        CREATE TABLE IF NOT EXISTS counterparties(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, tax_id TEXT, contact TEXT, phone TEXT, email TEXT, address TEXT, UNIQUE(kind,name));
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
        """)
        # WMS v2: inventario por ubicación, trazabilidad y conteos cíclicos.
        c.executescript("""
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
        CREATE TABLE IF NOT EXISTS cycle_counts(
          id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, abc_class TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'ABIERTO', responsible TEXT, notes TEXT);
        CREATE TABLE IF NOT EXISTS cycle_count_lines(
          id INTEGER PRIMARY KEY, count_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
          system_qty REAL NOT NULL, physical_qty REAL, location_id INTEGER,
          FOREIGN KEY(count_id) REFERENCES cycle_counts(id),
          FOREIGN KEY(product_id) REFERENCES products(id));
        """)
        # Migración conservadora: asigna el stock legado a su ubicación principal, sin crear movimientos.
        for pr in c.execute("SELECT id,stock,location_id FROM products WHERE stock>0").fetchall():
            if pr["location_id"]:
                c.execute("""INSERT OR IGNORE INTO stock_locations(product_id,location_id,qty,source)
                              VALUES(?,?,?,'REAL')""",(pr["id"],pr["location_id"],pr["stock"]))
        # Ubicaciones propuestas para demostración, claramente identificadas.
        for code,desc in [("DEMO-A01","DEMO · Cut Outs"),("DEMO-A02","DEMO · Seccionadores"),
                          ("DEMO-B01","DEMO · Pararrayos"),("DEMO-C01","DEMO · Transformadores"),
                          ("DEMO-D01","DEMO · Reclosers"),("DEMO-Z01","DEMO · Zona de despacho")]:
            c.execute("INSERT OR IGNORE INTO locations(code,description) VALUES(?,?)",(code,desc))
        if not c.execute("SELECT id FROM users WHERE username='admin'").fetchone():
            c.execute("INSERT INTO users(username,password,role) VALUES(?,?,?)", ("admin","admin123","admin"))
        if not c.execute("SELECT id FROM locations LIMIT 1").fetchone():
            c.executemany("INSERT INTO locations(code,description) VALUES(?,?)", [
                ("A1","Zona A - Equipos eléctricos"),("B1","Zona B - Accesorios"),
                ("C1","Zona C - Herramientas"),("D1","Zona D - Materiales de instalación")])
        if not c.execute("SELECT id FROM products LIMIT 1").fetchone():
            loc = c.execute("SELECT id FROM locations WHERE code='A1'").fetchone()["id"]
            c.execute("""INSERT INTO products(code,barcode,description,brand,model,unit,category,min_stock,location_id,stock)
                         VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      ("IMG-001","775000000001","Interruptor termomagnético 3P  caja moldeada","Siemens","Ejemplo 160A","UND","Protección",2,loc,5))
            pid = c.execute("SELECT id FROM products WHERE code='IMG-001'").fetchone()["id"]
            c.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,counterparty,responsible,notes,user,stock_before,stock_after)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (datetime.now().strftime("%Y-%m-%d %H:%M"),"ENTRADA",pid,5,"OC-DEMO","Proveedor de ejemplo","Administrador","Stock inicial de demostración","admin",0,5))
        # Catálogo sintético solicitado: son referencias maestras, sin stock ni movimientos ficticios.
        osm = [
          ("OSM-27-12-800-310-SEF-RC15","OSM 27-12-800-310 SEF // RC-15","27-12-800-310","SEF","RC-15"),
          ("OSM-27-12-800-310-SEF-RC10","OSM 27-12-800-310 SEF // RC 10","27-12-800-310","SEF","RC 10"),
          ("OSM-27-12-800-310-RC10","OSM 27-12-800-310 // RC 10","27-12-800-310","","RC 10"),
          ("OSM-27-12-800-310-RC3","OSM 27-12-800-310 // RC 3","27-12-800-310","","RC 3"),
          ("OSM-38-12-800-300-SEF-RC10","OSM 38-12-800-300 SEF // RC 10","38-12-800-300","SEF","RC 10"),
          ("OSM-38-12-800-300-RC10","OSM 38-12-800-300 // RC 10","38-12-800-300","","RC 10"),
          ("OSM-38-16-800-300-SEF-RC10","OSM-38-16-800-300 SEF // RC-10","38-16-800-300","SEF","RC-10")]
        for code, desc, model, sef, rc in osm:
            c.execute("INSERT OR IGNORE INTO products(code,description,brand,model,unit,category,min_stock,stock) VALUES(?,?,?,?,?,?,0,0)", (code,desc,"OSM",model,"UND",f"OSM · {sef or 'Estándar'} · {rc}"))

def login_required(f):
    @wraps(f)
    def wrap(*a, **kw):
        if not session.get("user"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrap

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        u, p = request.form.get("username",""), request.form.get("password","")
        with db() as c:
            row = c.execute("SELECT * FROM users WHERE username=? AND password=?", (u,p)).fetchone()
        if row:
            session["user"], session["role"] = row["username"], row["role"]
            return redirect(url_for("index"))
        flash("Usuario o contraseña incorrectos.")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/")
@login_required
def index():
    with db() as c:
        stats = {
          "products": c.execute("SELECT COUNT(*) n FROM products WHERE active=1").fetchone()["n"],
          "units": c.execute("SELECT COALESCE(SUM(stock),0) n FROM products WHERE active=1").fetchone()["n"],
          "low": c.execute("SELECT COUNT(*) n FROM products WHERE active=1 AND stock<=min_stock").fetchone()["n"],
          "in": c.execute("SELECT COUNT(*) n FROM movements WHERE kind='ENTRADA' AND date LIKE ?", (datetime.now().strftime("%Y-%m-%d")+"%",)).fetchone()["n"],
          "out": c.execute("SELECT COUNT(*) n FROM movements WHERE kind='SALIDA' AND date LIKE ?", (datetime.now().strftime("%Y-%m-%d")+"%",)).fetchone()["n"]
        }
        recent = c.execute("""SELECT m.*,p.code,p.description FROM movements m JOIN products p ON p.id=m.product_id ORDER BY m.id DESC LIMIT 8""").fetchall()
        low = c.execute("SELECT code,description,stock,min_stock,unit FROM products WHERE active=1 AND stock<=min_stock ORDER BY description LIMIT 8").fetchall()
    return render_template("index.html", stats=stats, recent=recent, low=low)

@app.route("/products", methods=["GET","POST"])
@login_required
def products():
    with db() as c:
        if request.method == "POST":
            try:
                c.execute("""INSERT INTO products(code,barcode,description,brand,model,unit,category,min_stock,location_id)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (request.form["code"].strip(), request.form.get("barcode") or None, request.form["description"].strip(),
                     request.form.get("brand"),request.form.get("model"),request.form.get("unit") or "UND",
                     request.form.get("category"),float(request.form.get("min_stock") or 0),
                     int(request.form["location_id"]) if request.form.get("location_id") else None))
                flash("Producto registrado correctamente.")
            except sqlite3.IntegrityError:
                flash("No se pudo registrar: el código interno o código de barras ya existe.")
            except ValueError:
                flash("Revisa los datos numéricos.")
            return redirect(url_for("products"))
        rows = c.execute("""SELECT p.*,l.code loc FROM products p LEFT JOIN locations l ON l.id=p.location_id
                            WHERE p.active=1 ORDER BY p.description""").fetchall()
        locs = c.execute("SELECT * FROM locations ORDER BY code").fetchall()
    return render_template("products.html", products=rows, locations=locs)

@app.route("/locations", methods=["GET","POST"])
@login_required
def locations():
    with db() as c:
        if request.method == "POST":
            try:
                c.execute("INSERT INTO locations(code,description) VALUES(?,?)",
                          (request.form["code"].strip(),request.form.get("description","")))
                flash("Ubicación creada.")
            except sqlite3.IntegrityError:
                flash("Ese código de ubicación ya existe.")
            return redirect(url_for("locations"))
        rows = c.execute("SELECT l.*,COUNT(p.id) total FROM locations l LEFT JOIN products p ON p.location_id=l.id GROUP BY l.id ORDER BY l.code").fetchall()
    return render_template("locations.html", locations=rows)

@app.route("/movement/<kind>", methods=["GET","POST"])
@login_required
def movement(kind):
    if kind not in ("ENTRADA","SALIDA"):
        return redirect(url_for("index"))
    with db() as c:
        if request.method == "POST":
            try:
                pid=int(request.form["product_id"]); qty=float(request.form["qty"])
                if qty <= 0: raise ValueError()
                p=c.execute("SELECT * FROM products WHERE id=? AND active=1",(pid,)).fetchone()
                if not p: raise ValueError()
                before=float(p["stock"])
                after=before+qty if kind=="ENTRADA" else before-qty
                if after < 0:
                    flash(f"Stock insuficiente. Disponible: {before:g} {p['unit']}.")
                    return redirect(url_for("movement",kind=kind))
                date=datetime.now().strftime("%Y-%m-%d %H:%M")
                c.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,counterparty,responsible,receiver,notes,user,stock_before,stock_after)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (date,kind,pid,qty,request.form.get("reference"),request.form.get("counterparty"),
                     request.form.get("responsible"),request.form.get("receiver"),request.form.get("notes"),
                     session["user"],before,after))
                c.execute("UPDATE products SET stock=? WHERE id=?",(after,pid))
                flash(f"{kind.title()} registrada. Nuevo stock: {after:g} {p['unit']}.")
            except (ValueError,KeyError):
                flash("Completa los campos obligatorios y verifica la cantidad.")
            return redirect(url_for("movement",kind=kind))
        prods=c.execute("SELECT id,code,description,barcode,stock,unit FROM products WHERE active=1 ORDER BY description").fetchall()
        parties=c.execute("SELECT name FROM counterparties WHERE kind=? ORDER BY name", ("PROVEEDOR" if kind=="ENTRADA" else "CLIENTE",)).fetchall()
    return render_template("movement.html", kind=kind, products=prods, parties=parties)

@app.route("/parties/<kind>", methods=["GET","POST"])
@login_required
def parties(kind):
    kind=kind.upper()
    if kind not in ("CLIENTE","PROVEEDOR"): return redirect(url_for("index"))
    with db() as c:
        if request.method=="POST":
            name=request.form.get("name","").strip()
            if not name: flash("El nombre es obligatorio.")
            else:
                try:
                    c.execute("INSERT INTO counterparties(kind,name,tax_id,contact,phone,email,address) VALUES(?,?,?,?,?,?,?)",(kind,name,request.form.get("tax_id"),request.form.get("contact"),request.form.get("phone"),request.form.get("email"),request.form.get("address")))
                    flash(f"{kind.title()} registrado correctamente.")
                except sqlite3.IntegrityError: flash("Ese nombre ya está registrado en el maestro.")
            return redirect(url_for("parties",kind=kind))
        rows=c.execute("SELECT * FROM counterparties WHERE kind=? ORDER BY name",(kind,)).fetchall()
    return render_template("parties.html",kind=kind,parties=rows)

@app.route("/inventory")
@login_required
def inventory():
    q=request.args.get("q","").strip()
    with db() as c:
        rows=c.execute("""SELECT p.*,l.code loc FROM products p LEFT JOIN locations l ON l.id=p.location_id
          WHERE p.active=1 AND (p.code LIKE ? OR p.barcode LIKE ? OR p.description LIKE ?) ORDER BY p.description""",
          (f"%{q}%",f"%{q}%",f"%{q}%")).fetchall()
        choices=c.execute("SELECT code,description FROM products WHERE active=1 ORDER BY description").fetchall()
    return render_template("inventory.html", products=rows, q=q, choices=choices)

@app.route("/kardex")
@login_required
def kardex():
    q=request.args.get("q","").strip()
    with db() as c:
        rows=c.execute("""SELECT m.*,p.code,p.description,p.unit FROM movements m JOIN products p ON p.id=m.product_id
          WHERE p.code LIKE ? OR p.description LIKE ? ORDER BY m.id DESC LIMIT 300""",(f"%{q}%",f"%{q}%")).fetchall()
        choices=c.execute("SELECT code,description FROM products WHERE active=1 ORDER BY description").fetchall()
    return render_template("kardex.html", movements=rows, q=q, choices=choices)

@app.route("/adjust", methods=["GET","POST"])
@login_required
def adjust():
    with db() as c:
        if request.method=="POST":
            try:
                pid=int(request.form["product_id"]); new=float(request.form["new_stock"])
                reason=request.form["reason"].strip()
                if new<0 or not reason: raise ValueError()
                p=c.execute("SELECT * FROM products WHERE id=?",(pid,)).fetchone()
                old=float(p["stock"])
                c.execute("INSERT INTO adjustments(date,product_id,old_stock,new_stock,reason,responsible) VALUES(?,?,?,?,?,?)",
                          (datetime.now().strftime("%Y-%m-%d %H:%M"),pid,old,new,reason,session["user"]))
                delta=new-old
                if delta:
                    c.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,responsible,notes,user,stock_before,stock_after)
                                  VALUES(?,?,?,?,?,?,?,?,?,?)""",
                              (datetime.now().strftime("%Y-%m-%d %H:%M"),"AJUSTE",pid,abs(delta),"INVENTARIO FISICO",session["user"],reason,session["user"],old,new))
                c.execute("UPDATE products SET stock=? WHERE id=?",(new,pid))
                flash("Ajuste de inventario registrado.")
            except (ValueError,KeyError):
                flash("Verifica el producto, stock y motivo del ajuste.")
            return redirect(url_for("adjust"))
        prods=c.execute("SELECT id,code,description,stock,unit FROM products WHERE active=1 ORDER BY description").fetchall()
        adj=c.execute("SELECT a.*,p.code,p.description FROM adjustments a JOIN products p ON p.id=a.product_id ORDER BY a.id DESC LIMIT 30").fetchall()
    return render_template("adjust.html",products=prods,adjustments=adj)

@app.route("/transfers", methods=["GET","POST"])
@login_required
def transfers():
    with db() as c:
        if request.method=="POST":
            try:
                pid=int(request.form["product_id"]); src=int(request.form["from_location"])
                dst=int(request.form["to_location"]); qty=float(request.form["qty"])
                if src==dst or qty<=0: raise ValueError()
                p=c.execute("SELECT * FROM products WHERE id=? AND active=1",(pid,)).fetchone()
                if not p: raise ValueError()
                row=c.execute("SELECT qty FROM stock_locations WHERE product_id=? AND location_id=?",(pid,src)).fetchone()
                available=float(row["qty"]) if row else 0
                if qty>available: raise ValueError("Stock insuficiente en ubicación de origen.")
                c.execute("UPDATE stock_locations SET qty=qty-? WHERE product_id=? AND location_id=?",(qty,pid,src))
                c.execute("""INSERT INTO stock_locations(product_id,location_id,qty,source) VALUES(?,?,?,'DEMO')
                             ON CONFLICT(product_id,location_id) DO UPDATE SET qty=qty+excluded.qty""",(pid,dst,qty))
                c.execute("""INSERT INTO movements(date,kind,product_id,qty,reference,responsible,notes,user,stock_before,stock_after)
                             VALUES(?,?,?,?,?,?,?,?,?,?)""",(datetime.now().strftime("%Y-%m-%d %H:%M"),"TRASLADO",pid,qty,
                             f"{src}->{dst}",session["user"],"Traslado interno por ubicación",session["user"],p["stock"],p["stock"]))
                flash("Traslado registrado por ubicación.")
            except (ValueError,KeyError) as e: flash(str(e) or "Verifica los datos del traslado.")
            return redirect(url_for("transfers"))
        products=c.execute("SELECT id,code,description,stock,unit FROM products WHERE active=1 ORDER BY description").fetchall()
        locations=c.execute("SELECT * FROM locations ORDER BY code").fetchall()
        recent=c.execute("""SELECT m.*,p.code,p.description FROM movements m JOIN products p ON p.id=m.product_id
                            WHERE m.kind='TRASLADO' ORDER BY m.id DESC LIMIT 30""").fetchall()
    return render_template("transfers.html",products=products,locations=locations,recent=recent)

@app.route("/stock-locations")
@login_required
def stock_locations():
    with db() as c:
        rows=c.execute("""SELECT p.code,p.description,p.unit,l.code loc,sl.qty,sl.source
                          FROM stock_locations sl JOIN products p ON p.id=sl.product_id
                          JOIN locations l ON l.id=sl.location_id ORDER BY p.code,l.code""").fetchall()
    return render_template("stock_locations.html",rows=rows)

@app.route("/cycle-counts", methods=["GET","POST"])
@login_required
def cycle_counts():
    with db() as c:
        if request.method=="POST":
            abc=request.form.get("abc_class","A")
            if abc not in ("A","B","C"): abc="A"
            cur=c.execute("INSERT INTO cycle_counts(created_at,abc_class,responsible,notes) VALUES(?,?,?,?)",
                          (datetime.now().strftime("%Y-%m-%d %H:%M"),abc,session["user"],request.form.get("notes")))
            cid=cur.lastrowid
            prods=c.execute("SELECT id,stock,location_id FROM products WHERE active=1 ORDER BY code").fetchall()
            for p in prods:
                c.execute("INSERT INTO cycle_count_lines(count_id,product_id,system_qty,location_id) VALUES(?,?,?,?)",
                          (cid,p["id"],p["stock"],p["location_id"]))
            flash(f"Conteo {abc} creado con {len(prods)} productos. Completa el conteo físico desde la hoja de conteo.")
            return redirect(url_for("cycle_counts"))
        counts=c.execute("SELECT * FROM cycle_counts ORDER BY id DESC LIMIT 30").fetchall()
        lines=c.execute("""SELECT cl.*,p.code,p.description FROM cycle_count_lines cl JOIN products p ON p.id=cl.product_id
                           ORDER BY cl.id DESC LIMIT 100""").fetchall()
    return render_template("cycle_counts.html",counts=counts,lines=lines)

@app.route("/import-inventory")
@login_required
def import_inventory():
    return render_template("import_inventory.html")

@app.route("/export/<kind>")
@login_required
def export(kind):
    with db() as c:
        if kind=="inventory":
            rows=c.execute("""SELECT p.code,p.barcode,p.description,p.brand,p.model,p.unit,p.category,p.stock,p.min_stock,l.code location
                              FROM products p LEFT JOIN locations l ON l.id=p.location_id WHERE p.active=1 ORDER BY p.code""").fetchall()
            headers=["Código","Código de barras","Descripción","Marca","Modelo","Unidad","Categoría","Stock","Stock mínimo","Ubicación"]
            data=[[r["code"],r["barcode"],r["description"],r["brand"],r["model"],r["unit"],r["category"],r["stock"],r["min_stock"],r["location"]] for r in rows]
        else:
            rows=c.execute("""SELECT m.date,m.kind,p.code,p.description,m.qty,p.unit,m.reference,m.counterparty,m.responsible,m.receiver,m.notes,m.stock_before,m.stock_after
                              FROM movements m JOIN products p ON p.id=m.product_id ORDER BY m.id DESC""").fetchall()
            headers=["Fecha","Tipo","Código","Descripción","Cantidad","Unidad","Referencia","Proveedor/Cliente","Responsable","Recibido por","Observaciones","Stock anterior","Stock posterior"]
            data=[[r[h] for h in ["date","kind","code","description","qty","unit","reference","counterparty","responsible","receiver","notes","stock_before","stock_after"]] for r in rows]
    output=io.StringIO()
    w=csv.writer(output,delimiter=";"); w.writerow(headers); w.writerows(data)
    return Response("\ufeff"+output.getvalue(),mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition":f"attachment; filename=IMG_{kind}.csv"})

if __name__=="__main__":
    init_db()
    app.run(host="127.0.0.1",port=5000,debug=False)
