IMG EQUIPAMIENTOS S.A.C. — MINI WMS v2
=====================================

Esta versión amplía el WMS Flask + SQLite original. Se conserva la aplicación base y se agregan:
- distribución de stock por ubicación (tabla stock_locations);
- ubicaciones propuestas DEMO claramente rotuladas;
- trazabilidad de números de serie (incluye observaciones para duplicados);
- traslados internos con validación de stock en ubicación de origen;
- generación de hojas de conteo cíclico ABC;
- pantalla de importación e instrucciones para el inventario inicial;
- importador del Excel original con reporte JSON.

REQUISITOS
- Python 3.10 o superior
- pip

INSTALACIÓN
1. Descomprime el ZIP en una carpeta.
2. Abre una terminal en esa carpeta.
3. Crea un entorno virtual (recomendado):
   python -m venv .venv
   Windows: .venv\\Scripts\\activate
   macOS/Linux: source .venv/bin/activate
4. Instala dependencias:
   pip install -r requirements.txt
5. Inicializa la base y arranca:
   python app.py
6. Abre http://127.0.0.1:5000

Acceso inicial del proyecto original: admin / admin123.
Cambia esta contraseña antes de cualquier uso real. La autenticación heredada del proyecto usa contraseñas en texto plano; requiere endurecimiento antes de producción.

IMPORTAR INVENTARIO EXCEL
1. Detén el servidor Flask.
2. Asegúrate de que app.py se haya ejecutado al menos una vez (crea las tablas v2).
3. Ejecuta:
   python import_initial_inventory.py "Inventario CUT OUTS y CUCHILLAS actualizado.xlsx"
4. Revisa reporte_importacion_inventario.json.
5. Reinicia python app.py.

El importador es conservador: agrupa DETALLE por código, importa cantidades de las hojas Pararrayos/Transformadores/Reclosers y guarda las series disponibles. Las series repetidas se conservan marcadas como duplicadas; las series vacías no se inventan. Si ya existen movimientos para un producto, el importador omite su actualización para evitar sobrescribir movimientos posteriores.

DATOS REALES Y DEMO
- Los productos/cantidades/series se obtienen del Excel de inventario.
- Las ubicaciones DEMO-A01...DEMO-D01 son propuestas para presentación; no implican que el almacén físico tenga esa distribución.
- No se generan salidas, picking ni despachos ficticios.
- La carga inicial se registra como movimiento técnico STOCK-INICIAL-EXCEL para trazabilidad, no como recepción física nueva.
- La conexión con Manager PRO no está implementada ni simulada.

MÓDULOS NUEVOS
- Traslados: /transfers
- Stock por ubicación: /stock-locations
- Conteos ABC: /cycle-counts
- Importación: /import-inventory

LIMITACIONES / PENDIENTES
- La hoja de conteo ABC genera sesiones y líneas de conteo; aún no incluye captura/conciliación del conteo físico.
- La distribución por ubicación del inventario importado es una propuesta DEMO por familia.
- El stock agregado existente en products.stock sigue siendo el total global. Los movimientos de entrada/salida heredados aún no distribuyen automáticamente cantidades por ubicación; para operación real debe completarse esa integración.
- No hay lectura directa de QR/código de barras ni integración ERP.
- No se debe usar como sistema productivo sin validar ubicaciones reales, respaldos, roles y seguridad.
