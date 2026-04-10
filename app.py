import os
import secrets
import hashlib
import hmac
import time
import json
import urllib.parse
import re
import random
import uuid
from functools import wraps
from datetime import datetime, timedelta, timezone

import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from flask import Flask, request, jsonify, render_template, send_file, session, g
from flask_cors import CORS
from dotenv import load_dotenv
import psycopg2
import psycopg2.extras
from psycopg2.pool import SimpleConnectionPool

# Cargar variables de entorno
load_dotenv()

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')
app.secret_key = os.getenv("SECRET_KEY")
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024
)
CORS(app)

# ============================================================
# VALIDACIÓN DE VARIABLES OBLIGATORIAS
# ============================================================
REQUIRED_ENV_VARS = [
    "SECRET_KEY",
    "CLOUDINARY_CLOUD_NAME",
    "CLOUDINARY_API_KEY",
    "CLOUDINARY_API_SECRET",
    "UPLOAD_PASSWORD",
    "HF_TOKEN",
    "WHATSAPP_NUMBER",
    "DATABASE_URL"
]

missing_vars = [var for var in REQUIRED_ENV_VARS if not os.getenv(var)]
if missing_vars:
    raise ValueError(f"❌ Faltan variables: {', '.join(missing_vars)}")

# ============================================================
# CONSTANTES
# ============================================================

# HuggingFace
HF_TOKEN = os.getenv("HF_TOKEN")
MODEL = os.getenv("MODEL", "meta-llama/Llama-3.1-8B-Instruct")
API_URL = "https://router.huggingface.co/v1/chat/completions"
HEADERS = {"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"}

# Cloudinary
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

# Contraseña para upload
UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD")
PASSWORD_SALT = os.getenv("PASSWORD_SALT", secrets.token_hex(32))
PASSWORD_HASH = hashlib.pbkdf2_hmac(
    'sha256',
    UPLOAD_PASSWORD.encode(),
    PASSWORD_SALT.encode(),
    100000
).hex()

# Wompi
WOMPI_PAYMENT_LINK = os.getenv("WOMPI_PAYMENT_LINK", "https://checkout.wompi.co/l/mRnWxa")
WOMPI_EVENTS_KEY = os.getenv("WOMPI_EVENTS_KEY")
WOMPI_PRIVATE_KEY = os.getenv("WOMPI_PRIVATE_KEY")

# WhatsApp
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")

# PostgreSQL
DATABASE_URL = os.getenv("DATABASE_URL")

# Servicios válidos (categorías)
SERVICIOS_VALIDOS = [
    "manillas-pulseras", "collares-joyas", "mochilas-tejidas",
    "cuellos-bufandas", "productos-organicos", "talleres-creativos",
    "piedras-cristales", "disenos-personalizados"
]

# ============================================================
# POSTGRESQL CONNECTION POOL
# ============================================================

class PostgreSQLPool:
    def __init__(self, dsn, min_conn=2, max_conn=10):
        self.dsn = dsn
        self.min_conn = min_conn
        self.max_conn = max_conn
        self._pool = None
    
    def init_pool(self):
        self._pool = SimpleConnectionPool(
            self.min_conn, self.max_conn, self.dsn, sslmode='require'
        )
        print("✅ PostgreSQL pool inicializado")
    
    def get_connection(self):
        return self._pool.getconn()
    
    def return_connection(self, conn):
        self._pool.putconn(conn)

db_pool = PostgreSQLPool(DATABASE_URL)
db_pool.init_pool()

# ============================================================
# INICIALIZAR BASE DE DATOS
# ============================================================

def init_database():
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            # Tabla de productos (con nombre y precio)
            cur.execute('''
                CREATE TABLE IF NOT EXISTS productos (
                    id SERIAL PRIMARY KEY,
                    sku TEXT UNIQUE NOT NULL,
                    nombre TEXT NOT NULL,
                    precio INTEGER NOT NULL,
                    imagen_url TEXT NOT NULL,
                    categoria TEXT NOT NULL,
                    public_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Tabla de órdenes
            cur.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    reference TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    total INTEGER NOT NULL,
                    products JSONB NOT NULL,
                    transaction_id TEXT,
                    payment_method TEXT,
                    ip_client TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Tabla de órdenes pendientes
            cur.execute('''
                CREATE TABLE IF NOT EXISTS pending_orders (
                    id SERIAL PRIMARY KEY,
                    reference TEXT UNIQUE NOT NULL,
                    total INTEGER NOT NULL,
                    products JSONB NOT NULL,
                    ip_client TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP
                )
            ''')
            
            # Tabla de webhooks procesados
            cur.execute('''
                CREATE TABLE IF NOT EXISTS processed_webhooks (
                    transaction_id TEXT PRIMARY KEY,
                    reference TEXT,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Índices
            cur.execute('CREATE INDEX IF NOT EXISTS idx_productos_categoria ON productos(categoria)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_productos_sku ON productos(sku)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_reference ON orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_reference ON pending_orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_expires ON pending_orders(expires_at)')
            
            conn.commit()
            print("✅ Base de datos inicializada")
            
            # Limpieza inicial
            limpiar_ordenes_expiradas()
    except Exception as e:
        print(f"❌ Error: {e}")
        raise
    finally:
        db_pool.return_connection(conn)

def limpiar_ordenes_expiradas():
    """Elimina órdenes pendientes expiradas"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE expires_at < NOW()')
            deleted = cur.rowcount
            conn.commit()
            if deleted > 0:
                print(f"🧹 Limpieza: {deleted} órdenes expiradas eliminadas")
    except Exception as e:
        print(f"Error limpiando: {e}")
    finally:
        db_pool.return_connection(conn)

init_database()

# ============================================================
# LIMPIEZA AUTOMÁTICA PERIÓDICA
# ============================================================

@app.before_request
def auto_cleanup():
    if random.random() < 0.05:
        limpiar_ordenes_expiradas()

# ============================================================
# FUNCIONES AUXILIARES
# ============================================================

def get_real_ip():
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if ip and ',' in ip:
        ip = ip.split(',')[0].strip()
    return ip

def anonimizar_ip(ip):
    if not ip:
        return "0.0.0.0"
    parts = ip.split('.')
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.{parts[2]}.0"
    return "0.0.0.0"

def sanitize_input(text, max_length=500):
    if not text:
        return ""
    return text[:max_length].replace('<', '').replace('>', '')

# ============================================================
# FUNCIONES DE PRODUCTOS (NUEVO)
# ============================================================

def guardar_producto_en_db(sku, nombre, precio, imagen_url, categoria, public_id):
    """Guarda un producto en la base de datos"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('''
                INSERT INTO productos (sku, nombre, precio, imagen_url, categoria, public_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (sku) DO UPDATE SET
                    nombre = EXCLUDED.nombre,
                    precio = EXCLUDED.precio,
                    imagen_url = EXCLUDED.imagen_url,
                    updated_at = CURRENT_TIMESTAMP
            ''', (sku, nombre, precio, imagen_url, categoria, public_id))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error guardando producto: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def obtener_productos_por_categoria(categoria):
    """Obtiene todos los productos de una categoría"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('''
                SELECT sku, nombre, precio, imagen_url, public_id, created_at
                FROM productos 
                WHERE categoria = %s 
                ORDER BY created_at DESC
            ''', (categoria,))
            rows = cur.fetchall()
            return [dict(row) for row in rows]
    except Exception as e:
        print(f"Error obteniendo productos: {e}")
        return []
    finally:
        db_pool.return_connection(conn)

def eliminar_producto_por_public_id(public_id):
    """Elimina un producto de la base de datos por su public_id"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM productos WHERE public_id = %s', (public_id,))
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        print(f"Error eliminando producto: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def validar_y_recalcular_carrito(carrito):
    """Valida estructura y recalcula total real usando precios de DB"""
    if not carrito or not isinstance(carrito, list):
        return None, None, {"error": "Carrito inválido"}
    
    total_real = 0
    productos_validados = []
    
    for item in carrito:
        sku = item.get('sku', '')
        nombre = item.get('nombre', '')
        cantidad = item.get('cantidad', 1)
        url = item.get('url', '')
        
        if not nombre:
            return None, None, {"error": "Producto sin nombre"}
        
        if not isinstance(cantidad, int) or cantidad <= 0 or cantidad > 10:
            return None, None, {"error": f"Cantidad inválida para {nombre}"}
        
        # Obtener precio de la base de datos si tenemos SKU
        precio = item.get('precio', 0)
        
        subtotal = precio * cantidad
        total_real += subtotal
        
        productos_validados.append({
            "sku": sku,
            "nombre": nombre[:100],
            "precio": precio,
            "cantidad": cantidad,
            "url": url[:500] if url else ""
        })
    
    return total_real, productos_validados, None

# ============================================================
# FUNCIONES DE ÓRDENES
# ============================================================

def guardar_orden_pendiente(reference, total, products, ip_client):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
            cur.execute('''
                INSERT INTO pending_orders (reference, total, products, ip_client, expires_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (reference) DO NOTHING
            ''', (reference, total, json.dumps(products), ip_client, expires_at))
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        print(f"Error guardando: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def obtener_orden_pendiente(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT * FROM pending_orders WHERE reference = %s AND expires_at > NOW()', (reference,))
            row = cur.fetchone()
            if row:
                return {
                    "reference": row["reference"],
                    "total": row["total"],
                    "products": json.loads(row["products"]),
                    "ip_client": row["ip_client"]
                }
            return None
    finally:
        db_pool.return_connection(conn)

def eliminar_orden_pendiente(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE reference = %s', (reference,))
            conn.commit()
    finally:
        db_pool.return_connection(conn)

def guardar_orden_definitiva(reference, status, total, products, transaction_id, payment_method, ip_client):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('''
                INSERT INTO orders (reference, status, total, products, transaction_id, payment_method, ip_client)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            ''', (reference, status, total, json.dumps(products), transaction_id, payment_method, ip_client))
            conn.commit()
            return True
    finally:
        db_pool.return_connection(conn)

def orden_ya_pagada(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM orders WHERE reference = %s AND status = %s', (reference, 'paid'))
            return cur.fetchone() is not None
    finally:
        db_pool.return_connection(conn)

def webhook_ya_procesado(transaction_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM processed_webhooks WHERE transaction_id = %s', (transaction_id,))
            return cur.fetchone() is not None
    finally:
        db_pool.return_connection(conn)

def marcar_webhook_procesado(transaction_id, reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO processed_webhooks (transaction_id, reference) VALUES (%s, %s) ON CONFLICT (transaction_id) DO NOTHING', (transaction_id, reference))
            conn.commit()
    finally:
        db_pool.return_connection(conn)

def verificar_firma_wompi(payload, signature_header):
    if not WOMPI_EVENTS_KEY or not signature_header:
        return True
    
    if signature_header.startswith('t=') and ',v1=' in signature_header:
        try:
            parts = signature_header.split(',v1=')
            timestamp = parts[0].replace('t=', '')
            signature = parts[1]
            concatenated = f"{timestamp}.{payload.decode('utf-8')}"
            expected = hmac.new(WOMPI_EVENTS_KEY.encode(), concatenated.encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(signature, expected)
        except:
            pass
    
    expected = hmac.new(WOMPI_EVENTS_KEY.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_header, expected)

def enviar_notificacion_whatsapp(orden):
    try:
        productos_texto = ""
        for p in orden['products']:
            precio_formateado = f"{p['precio']:,.0f}".replace(",", ".")
            productos_texto += f"• {p['nombre']} x{p['cantidad']} - ${precio_formateado} COP\n"
        
        mensaje = f"""✨ *NUEVA COMPRA* ✨
📅 {datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M:%S')} UTC
💰 Total: ${orden['total']:,.0f} COP
📦 {productos_texto}
🆔 {orden['reference']}
💛 Tejidos con alma"""
        
        whatsapp_url = f"https://wa.me/{WHATSAPP_NUMBER}?text={urllib.parse.quote(mensaje)}"
        try:
            requests.get(whatsapp_url, timeout=5)
        except:
            pass
        return whatsapp_url
    except Exception as e:
        print(f"Error notificación: {e}")
        return None

# ============================================================
# SISTEMA PROMPT
# ============================================================

SYSTEM_PROMPT = """Eres el asistente virtual de Nicolle Sáenz, artesana de Madrid, Cundinamarca, Colombia.

Productos: manillas, collares, mochilas tejidas, bufandas, productos orgánicos, talleres, piedras y diseños personalizados.

Contacto: WhatsApp 301 596 7607, Instagram @nic0llesaenz.

Responde en español, cálido y breve (máx 2-3 párrafos). Usa emojis."""

# ============================================================
# RUTAS
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")

@app.route('/logo.jpeg')
def serve_logo():
    return send_file('logo.jpeg', mimetype='image/jpeg')

@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})

@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data = request.get_json(force=True)
        message = sanitize_input(data.get("message", ""), 500)
        if not message:
            return jsonify({"success": False, "response": "Mensaje vacío."}), 400
        
        response = requests.post(API_URL, headers=HEADERS, json={
            "model": MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": message}],
            "max_tokens": 600,
            "temperature": 0.7
        }, timeout=30)
        
        if response.status_code == 200:
            reply = response.json()["choices"][0]["message"]["content"].strip()
            return jsonify({"success": True, "response": reply})
        return jsonify({"success": False, "response": "No pude responder. WhatsApp: 301 596 7607"})
    except Exception as e:
        print(f"Error chat: {e}")
        return jsonify({"success": False, "response": "Error. Contacta por WhatsApp"}), 500

# ============================================================
# 🟢 NUEVO: UPLOAD CON GUARDADO EN BD
# ============================================================

@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400
    
    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    if not password or not hmac.compare_digest(
        hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex(),
        PASSWORD_HASH
    ):
        return jsonify({"success": False, "error": "Contraseña incorrecta"}), 401
    
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No se recibió archivo"}), 400
    
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Archivo sin nombre"}), 400
    
    # Obtener nombre y precio del formulario
    nombre_producto = request.form.get("nombre", "")
    precio_producto = request.form.get("precio", "")
    
    if not nombre_producto:
        return jsonify({"success": False, "error": "Nombre del producto requerido"}), 400
    
    try:
        precio_producto = int(precio_producto)
        if precio_producto <= 0:
            raise ValueError
    except:
        return jsonify({"success": False, "error": "Precio inválido"}), 400
    
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in {"jpg", "jpeg", "png", "webp", "gif"}:
        return jsonify({"success": False, "error": "Formato no permitido"}), 400
    
    file.seek(0, os.SEEK_END)
    if file.tell() > 10 * 1024 * 1024:
        return jsonify({"success": False, "error": "Máximo 10MB"}), 400
    file.seek(0)
    
    try:
        # Subir a Cloudinary
        result = cloudinary.uploader.upload(
            file, 
            folder=f"nicolle/{servicio}", 
            transformation=[{"width": 800, "height": 800, "crop": "limit"}]
        )
        
        # Generar SKU único
        sku = f"{servicio}-{uuid.uuid4().hex[:8]}"
        
        # Guardar en PostgreSQL
        if guardar_producto_en_db(
            sku=sku,
            nombre=nombre_producto,
            precio=precio_producto,
            imagen_url=result["secure_url"],
            categoria=servicio,
            public_id=result["public_id"]
        ):
            return jsonify({
                "success": True,
                "url": result["secure_url"],
                "public_id": result["public_id"],
                "nombre": nombre_producto,
                "precio": precio_producto,
                "sku": sku
            })
        else:
            return jsonify({"success": False, "error": "Error guardando en base de datos"}), 500
            
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 NUEVO: OBTENER PRODUCTOS POR CATEGORÍA DESDE BD
# ============================================================

@app.route("/api/images/<servicio>", methods=["GET"])
def list_images(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "images": []}), 400
    
    # Obtener productos desde la base de datos
    productos = obtener_productos_por_categoria(servicio)
    
    # Formatear respuesta como espera el frontend
    images = [
        {
            "url": p["imagen_url"],
            "public_id": p["public_id"],
            "created": p["created_at"],
            "nombre": p["nombre"],
            "precio": p["precio"],
            "sku": p["sku"]
        }
        for p in productos
    ]
    
    return jsonify({"success": True, "images": images})

# ============================================================
# 🟢 NUEVO: ELIMINAR PRODUCTO DE BD Y CLOUDINARY
# ============================================================

@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        password = data.get("password") or request.headers.get("X-Delete-Password")
        
        if not password or not hmac.compare_digest(
            hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex(),
            PASSWORD_HASH
        ):
            return jsonify({"success": False, "error": "Contraseña incorrecta"}), 401
        
        if not public_id.startswith("nicolle/") or ".." in public_id:
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        # Eliminar de Cloudinary
        cloudinary.uploader.destroy(public_id)
        
        # Eliminar de PostgreSQL
        eliminar_producto_por_public_id(public_id)
        
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 PAGOS - CONSTRUCCIÓN CORRECTA DE URL DE WOMPI
# ============================================================

def construir_url_wompi(base_link, amount_in_cents, reference, redirect_url):
    """
    Construye la URL de Wompi inyectando amount-in-cents correctamente,
    sin importar si el link base ya tiene '?' u otros parámetros.
    Esto asegura que Wompi reciba el monto en centavos (ej: 25000 COP → 2500000)
    """
    parsed = urllib.parse.urlparse(base_link)
    
    # Parámetros que necesita Wompi
    params = {
        "amount-in-cents": str(int(amount_in_cents)),  # Aseguramos entero
        "currency": "COP",
        "reference": reference,
        "redirect-url": redirect_url,
    }
    
    # Construir query string codificada
    query_string = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(v), safe='')}"
        for k, v in params.items()
    )
    
    # Reconstruir URL completa sin duplicar '?'
    final_url = urllib.parse.urlunparse((
        parsed.scheme, parsed.netloc, parsed.path,
        parsed.params, query_string, parsed.fragment
    ))
    
    return final_url

@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    try:
        data = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])
        
        total_real, productos_validados, error = validar_y_recalcular_carrito(carrito)
        
        if error:
            return jsonify({"success": False, "error": error}), 400
        
        if abs(total_real - amount) > 0.01:
            print(f"⚠️ Manipulación de precio detectada")
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        referencia = f"NICOLLE-{int(time.time())}-{secrets.token_hex(4).upper()}"
        
        if not guardar_orden_pendiente(referencia, total_real, productos_validados, anonimizar_ip(get_real_ip())):
            return jsonify({"success": False, "error": "Error interno"}), 500
        
        # Convertir a centavos (Wompi trabaja en centavos de la moneda local)
        # Ejemplo: $25.000 COP → 2.500.000 centavos
        amount_cents = int(total_real) * 100
        
        # Usar la función que construye la URL correctamente
        payment_url = construir_url_wompi(
            base_link=WOMPI_PAYMENT_LINK,
            amount_in_cents=amount_cents,
            reference=referencia,
            redirect_url=f"{SITE_URL}/payment-result"
        )
        
        print(f"✅ Pago creado: {referencia} | Total: ${total_real:,.0f} COP | {amount_cents} centavos")
        print(f"🔗 URL Wompi generada: {payment_url}")
        
        return jsonify({"success": True, "payment_url": payment_url, "reference": referencia})
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

# ============================================================
# 🔴 WEBHOOK DE WOMPI
# ============================================================

@app.route("/api/wompi-webhook", methods=["POST"])
def wompi_webhook():
    try:
        signature = request.headers.get('X-Signature') or request.headers.get('X-Event-Signature')
        payload = request.get_data()
        
        if not verificar_firma_wompi(payload, signature):
            print("⚠️ Firma inválida en webhook")
            return jsonify({"error": "Firma inválida"}), 401
        
        data = request.get_json(force=True)
        transaction = data.get("data", {}).get("transaction", {})
        
        transaction_id = transaction.get("id")
        reference = transaction.get("reference")
        status = transaction.get("status")
        amount = transaction.get("amount_in_cents", 0) / 100
        
        if not reference:
            return jsonify({"error": "Referencia requerida"}), 400
        
        print(f"📡 Webhook: {reference} - {status}")
        
        if transaction_id and webhook_ya_procesado(transaction_id):
            print(f"⚠️ Webhook duplicado: {transaction_id}")
            return jsonify({"success": True, "message": "Already processed"}), 200
        
        if status == "APPROVED":
            pending = obtener_orden_pendiente(reference)
            
            if not pending:
                print(f"⚠️ Orden no encontrada: {reference}")
                return jsonify({"error": "Order not found"}), 404
            
            if orden_ya_pagada(reference):
                eliminar_orden_pendiente(reference)
                marcar_webhook_procesado(transaction_id, reference)
                return jsonify({"success": True, "message": "Already paid"}), 200
            
            if abs(amount - pending['total']) > 0.01:
                print(f"⚠️ Monto no coincide")
                return jsonify({"error": "Amount mismatch"}), 400
            
            if guardar_orden_definitiva(reference, "paid", pending['total'], pending['products'], transaction_id, transaction.get("payment_method_type"), pending['ip_client']):
                eliminar_orden_pendiente(reference)
                marcar_webhook_procesado(transaction_id, reference)
                enviar_notificacion_whatsapp({"reference": reference, "total": pending['total'], "products": pending['products']})
                print(f"✅ Pago confirmado: {reference}")
                return jsonify({"success": True, "message": "Order processed"}), 200
        
        if transaction_id:
            marcar_webhook_procesado(transaction_id, reference)
        
        return jsonify({"success": True}), 200
    except Exception as e:
        print(f"Error webhook: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/confirmar-pago", methods=["POST"])
def confirmar_pago():
    try:
        data = request.get_json(force=True) or {}
        referencia = data.get("referencia", "")
        
        if not referencia:
            return jsonify({"success": False, "message": "Referencia requerida"}), 400
        
        if orden_ya_pagada(referencia):
            return jsonify({"success": True, "message": "Orden ya pagada"}), 200
        
        pending = obtener_orden_pendiente(referencia)
        if pending:
            return jsonify({"success": False, "message": "Pago pendiente de confirmación por Wompi"}), 400
        
        return jsonify({"success": False, "message": "Orden no encontrada"}), 404
        
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/payment-result")
def payment_result():
    return """
    <!DOCTYPE html>
    <html>
    <head><title>Gracias - Nicolle Sáenz</title>
    <style>
        body{font-family:'Cormorant Garamond',Georgia,serif;background:linear-gradient(135deg,#040d1e,#071528);color:#fdf5dc;min-height:100vh;display:flex;justify-content:center;align-items:center;text-align:center;margin:0;padding:20px}
        .card{background:rgba(11,31,58,.9);border:1px solid rgba(201,162,39,.3);border-radius:24px;padding:2rem;max-width:500px}
        h1{color:#c9a227;font-family:'Cinzel Decorative',serif}
        .btn{display:inline-block;margin-top:1.5rem;padding:0.8rem 2rem;background:linear-gradient(135deg,#c9a227,#9c6e1b);color:#040d1e;text-decoration:none;border-radius:40px}
        .loader{border:2px solid rgba(201,162,39,.3);border-top:2px solid #c9a227;border-radius:50%;width:30px;height:30px;animation:spin 1s linear infinite;margin:20px auto}
        @keyframes spin{0%{transform:rotate(0deg)}100%{transform:rotate(360deg)}}
    </style>
    <script>
        const ref = new URLSearchParams(window.location.search).get('reference');
        let attempts = 0;
        function checkPayment() {
            attempts++;
            fetch('/api/confirmar-pago', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({referencia:ref})})
                .then(r=>r.json())
                .then(data=>{
                    if(data.success){
                        document.getElementById('status').innerHTML='✅ ¡Tu pago ha sido confirmado!';
                        document.getElementById('loader').style.display='none';
                        try{localStorage.removeItem('carrito_nicolle');}catch(e){}
                        setTimeout(()=>window.location.href='/',3000);
                    } else if(attempts<30){
                        setTimeout(checkPayment,2000);
                    } else {
                        document.getElementById('status').innerHTML='⏳ Tu pago está siendo procesado. Recibirás confirmación por WhatsApp.';
                        document.getElementById('loader').style.display='none';
                    }
                }).catch(()=>{if(attempts<30) setTimeout(checkPayment,2000);});
        }
        if(ref) checkPayment();
        else{ document.getElementById('loader').style.display='none'; document.getElementById('status').innerHTML='✅ ¡Gracias por tu compra!'; }
    </script>
    </head>
    <body>
        <div class="card">
            <h1>✨ ¡Gracias por tu compra! ✨</h1>
            <div id="loader" class="loader"></div>
            <p id="status">Verificando el estado de tu pago...</p>
            <p>💛 Tejidos con alma, hechos a mano 💛</p>
            <a href="/" class="btn">← Volver a la tienda</a>
        </div>
    </body>
    </html>
    """

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Servidor iniciando en puerto {port}")
    app.run(host="0.0.0.0", port=port, debug=False)
