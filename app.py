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

load_dotenv()

app = Flask(__name__, static_folder='.', static_url_path='')
app.secret_key = os.getenv("SECRET_KEY")
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024
)
CORS(app, supports_credentials=True)

REQUIRED_ENV_VARS = [
    "SECRET_KEY","CLOUDINARY_CLOUD_NAME","CLOUDINARY_API_KEY",
    "CLOUDINARY_API_SECRET","UPLOAD_PASSWORD","HF_TOKEN",
    "WHATSAPP_NUMBER","DATABASE_URL","WOMPI_PUBLIC_KEY"
]
missing_vars = [var for var in REQUIRED_ENV_VARS if not os.getenv(var)]
if missing_vars:
    raise ValueError(f"❌ Faltan variables: {', '.join(missing_vars)}")

HF_TOKEN = os.getenv("HF_TOKEN")
MODEL = os.getenv("MODEL", "meta-llama/Llama-3.1-8B-Instruct")
API_URL = "https://router.huggingface.co/v1/chat/completions"
HEADERS = {"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"}

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD")
PASSWORD_SALT = os.getenv("PASSWORD_SALT")
PASSWORD_HASH = hashlib.pbkdf2_hmac(
    'sha256', UPLOAD_PASSWORD.encode(), PASSWORD_SALT.encode(), 100000
).hex()

# ✅ WOMPI: usar llave pública para checkout /p/ (NO el payment link /l/)
WOMPI_PUBLIC_KEY  = os.getenv("WOMPI_PUBLIC_KEY")   # pub_prod_XXXX o pub_test_XXXX
WOMPI_EVENTS_KEY  = os.getenv("WOMPI_EVENTS_KEY")
WOMPI_PRIVATE_KEY = os.getenv("WOMPI_PRIVATE_KEY")

WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL        = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")
DATABASE_URL    = os.getenv("DATABASE_URL")

SERVICIOS_VALIDOS = [
    "manillas-pulseras", "collares-joyas", "mochilas-tejidas",
    "cuellos-bufandas", "productos-organicos", "talleres-creativos",
    "piedras-cristales", "disenos-personalizados"
]

# ============================================================
# POSTGRESQL POOL
# ============================================================
class PostgreSQLPool:
    def __init__(self, dsn, min_conn=2, max_conn=10):
        self.dsn = dsn; self.min_conn = min_conn; self.max_conn = max_conn; self._pool = None
    def init_pool(self):
        self._pool = SimpleConnectionPool(self.min_conn, self.max_conn, self.dsn, sslmode='require')
        print("✅ PostgreSQL pool inicializado")
    def get_connection(self): return self._pool.getconn()
    def return_connection(self, conn): self._pool.putconn(conn)

db_pool = PostgreSQLPool(DATABASE_URL)
db_pool.init_pool()

def init_database():
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('''CREATE TABLE IF NOT EXISTS productos (
                id SERIAL PRIMARY KEY, sku TEXT UNIQUE NOT NULL, nombre TEXT NOT NULL,
                precio INTEGER NOT NULL, imagen_url TEXT NOT NULL, categoria TEXT NOT NULL,
                public_id TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY, reference TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', total INTEGER NOT NULL,
                products JSONB NOT NULL, transaction_id TEXT, payment_method TEXT,
                ip_client TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS pending_orders (
                id SERIAL PRIMARY KEY, reference TEXT UNIQUE NOT NULL, total INTEGER NOT NULL,
                products JSONB NOT NULL, ip_client TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, expires_at TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS processed_webhooks (
                transaction_id TEXT PRIMARY KEY, reference TEXT,
                processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, salt TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
            cur.execute('''CREATE TABLE IF NOT EXISTS favorites (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                url TEXT NOT NULL, nombre TEXT NOT NULL, precio INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, url))''')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_productos_categoria ON productos(categoria)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_productos_sku ON productos(sku)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_reference ON orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_reference ON pending_orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_expires ON pending_orders(expires_at)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id)')
            conn.commit()
            print("✅ Base de datos inicializada")
            limpiar_ordenes_expiradas()
    except Exception as e:
        print(f"❌ Error: {e}"); raise
    finally:
        db_pool.return_connection(conn)

def limpiar_ordenes_expiradas():
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE expires_at < NOW()')
            deleted = cur.rowcount; conn.commit()
            if deleted > 0: print(f"🧹 {deleted} órdenes expiradas eliminadas")
    except Exception as e: print(f"Error limpiando: {e}")
    finally: db_pool.return_connection(conn)

init_database()

@app.before_request
def auto_cleanup():
    if random.random() < 0.05: limpiar_ordenes_expiradas()

def get_real_ip():
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    return ip.split(',')[0].strip() if ip and ',' in ip else ip

def anonimizar_ip(ip):
    if not ip: return "0.0.0.0"
    parts = ip.split('.')
    return f"{parts[0]}.{parts[1]}.{parts[2]}.0" if len(parts)==4 else "0.0.0.0"

def sanitize_input(text, max_length=500):
    if not text: return ""
    return text[:max_length].replace('<','').replace('>','')

# ============================================================
# 👤 USUARIOS (login / registro)
# ============================================================
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

def hash_password(password, salt=None):
    """Hashea una contraseña con el mismo esquema (PBKDF2-SHA256) que ya usas
    para UPLOAD_PASSWORD, pero con una sal aleatoria distinta por usuario."""
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100000).hex()
    return pwd_hash, salt

def verify_password(password, salt, stored_hash):
    computed, _ = hash_password(password, salt)
    return hmac.compare_digest(computed, stored_hash)

def crear_usuario(name, identificador, password):
    """identificador = correo o celular. Devuelve el id del usuario o None si ya existe."""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            pwd_hash, salt = hash_password(password)
            cur.execute('''INSERT INTO users (name, email, password_hash, salt)
                VALUES (%s,%s,%s,%s) RETURNING id''',
                (name, identificador.lower(), pwd_hash, salt))
            user_id = cur.fetchone()[0]
            conn.commit()
            return user_id
    except psycopg2.errors.UniqueViolation:
        conn.rollback(); return None
    except Exception as e:
        conn.rollback(); print(f"Error creando usuario: {e}"); return None
    finally:
        db_pool.return_connection(conn)

def obtener_usuario_por_email(identificador):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT id, name, email, password_hash, salt FROM users WHERE email=%s',
                (identificador.lower(),))
            row = cur.fetchone()
            return dict(row) if row else None
    finally:
        db_pool.return_connection(conn)

def obtener_usuario_por_id(user_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT id, name, email FROM users WHERE id=%s', (user_id,))
            row = cur.fetchone()
            return dict(row) if row else None
    finally:
        db_pool.return_connection(conn)

def login_required(f):
    """Decorador para proteger rutas futuras (historial de pedidos, perfil, etc.)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"success": False, "error": "Debes iniciar sesión"}), 401
        return f(*args, **kwargs)
    return decorated

# ============================================================
# ❤️ FAVORITOS (ligados al usuario autenticado, NO al navegador)
# ============================================================
def obtener_favoritos(user_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('''SELECT url, nombre, precio FROM favorites
                WHERE user_id=%s ORDER BY created_at DESC''', (user_id,))
            return [dict(r) for r in cur.fetchall()]
    finally:
        db_pool.return_connection(conn)

def toggle_favorito(user_id, url, nombre, precio):
    """Si ya existe lo elimina, si no existe lo agrega. Devuelve ('added'|'removed', lista_actual)."""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM favorites WHERE user_id=%s AND url=%s', (user_id, url))
            existe = cur.fetchone() is not None
            if existe:
                cur.execute('DELETE FROM favorites WHERE user_id=%s AND url=%s', (user_id, url))
                accion = 'removed'
            else:
                cur.execute('''INSERT INTO favorites (user_id, url, nombre, precio)
                    VALUES (%s,%s,%s,%s) ON CONFLICT (user_id, url) DO NOTHING''',
                    (user_id, url, nombre[:150], int(precio) if precio else 0))
                accion = 'added'
            conn.commit()
            return accion
    except Exception as e:
        conn.rollback(); print(f"Error toggle favorito: {e}"); return None
    finally:
        db_pool.return_connection(conn)

# ============================================================
# ✅ URL DE WOMPI — usando /p/ (checkout hosted) con public-key
# Los Payment Links /l/ NO soportan pasar el monto por URL.
# El checkout /p/ SÍ lo soporta y muestra el precio de una vez.
# ============================================================
def construir_url_wompi(amount_in_cents, reference, redirect_url):
    """
    Construye la URL del checkout hosted de Wompi.
    Endpoint: https://checkout.wompi.co/p/
    Parámetros requeridos: public-key, currency, amount-in-cents, reference, redirect-url
    amount_in_cents debe ser entero: $25.000 COP → 2500000
    """
    base = "https://checkout.wompi.co/p/"
    params = {
        "public-key":      WOMPI_PUBLIC_KEY,
        "currency":        "COP",
        "amount-in-cents": str(int(amount_in_cents)),
        "reference":       reference,
        "redirect-url":    redirect_url,
    }
    query = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(v), safe='')}"
        for k, v in params.items()
    )
    return f"{base}?{query}"

# ============================================================
# PRODUCTOS
# ============================================================
def guardar_producto_en_db(sku, nombre, precio, imagen_url, categoria, public_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('''INSERT INTO productos (sku, nombre, precio, imagen_url, categoria, public_id)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (sku) DO UPDATE SET nombre=EXCLUDED.nombre, precio=EXCLUDED.precio,
                imagen_url=EXCLUDED.imagen_url, updated_at=CURRENT_TIMESTAMP''',
                (sku, nombre, precio, imagen_url, categoria, public_id))
            conn.commit(); return True
    except Exception as e:
        print(f"Error guardando producto: {e}"); return False
    finally: db_pool.return_connection(conn)

def obtener_productos_por_categoria(categoria):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('''SELECT sku, nombre, precio, imagen_url, public_id, created_at
                FROM productos WHERE categoria=%s ORDER BY created_at DESC''', (categoria,))
            return [dict(r) for r in cur.fetchall()]
    except Exception as e:
        print(f"Error obteniendo productos: {e}"); return []
    finally: db_pool.return_connection(conn)

def eliminar_producto_por_public_id(public_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM productos WHERE public_id=%s', (public_id,))
            conn.commit(); return cur.rowcount > 0
    except Exception as e:
        print(f"Error eliminando: {e}"); return False
    finally: db_pool.return_connection(conn)

def validar_y_recalcular_carrito(carrito):
    if not carrito or not isinstance(carrito, list):
        return None, None, {"error": "Carrito inválido"}
    total_real = 0; productos_validados = []
    for item in carrito:
        nombre   = item.get('nombre', '')
        cantidad = item.get('cantidad', 1)
        precio   = item.get('precio', 0)
        if not nombre: return None, None, {"error": "Producto sin nombre"}
        if not isinstance(cantidad, int) or cantidad <= 0 or cantidad > 10:
            return None, None, {"error": f"Cantidad inválida para {nombre}"}
        total_real += precio * cantidad
        productos_validados.append({
            "sku": item.get('sku',''), "nombre": nombre[:100], "precio": precio,
            "cantidad": cantidad, "url": (item.get('url','') or '')[:500]
        })
    return total_real, productos_validados, None

# ============================================================
# ÓRDENES
# ============================================================
def guardar_orden_pendiente(reference, total, products, ip_client):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
            cur.execute('''INSERT INTO pending_orders (reference,total,products,ip_client,expires_at)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (reference) DO NOTHING''',
                (reference, total, json.dumps(products), ip_client, expires_at))
            conn.commit(); return cur.rowcount > 0
    except Exception as e:
        print(f"Error guardando: {e}"); return False
    finally: db_pool.return_connection(conn)

def obtener_orden_pendiente(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT * FROM pending_orders WHERE reference=%s AND expires_at>NOW()', (reference,))
            row = cur.fetchone()
            return {"reference":row["reference"],"total":row["total"],
                    "products":json.loads(row["products"]),"ip_client":row["ip_client"]} if row else None
    finally: db_pool.return_connection(conn)

def eliminar_orden_pendiente(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE reference=%s', (reference,)); conn.commit()
    finally: db_pool.return_connection(conn)

def guardar_orden_definitiva(reference, status, total, products, transaction_id, payment_method, ip_client):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('''INSERT INTO orders (reference,status,total,products,transaction_id,payment_method,ip_client)
                VALUES (%s,%s,%s,%s,%s,%s,%s)''',
                (reference,status,total,json.dumps(products),transaction_id,payment_method,ip_client))
            conn.commit(); return True
    finally: db_pool.return_connection(conn)

def orden_ya_pagada(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM orders WHERE reference=%s AND status=%s', (reference,'paid'))
            return cur.fetchone() is not None
    finally: db_pool.return_connection(conn)

def webhook_ya_procesado(transaction_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM processed_webhooks WHERE transaction_id=%s', (transaction_id,))
            return cur.fetchone() is not None
    finally: db_pool.return_connection(conn)

def marcar_webhook_procesado(transaction_id, reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO processed_webhooks (transaction_id,reference) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                (transaction_id, reference)); conn.commit()
    finally: db_pool.return_connection(conn)

def verificar_firma_wompi(payload, signature_header):
    if not WOMPI_EVENTS_KEY or not signature_header: return True
    if signature_header.startswith('t=') and ',v1=' in signature_header:
        try:
            parts = signature_header.split(',v1=')
            timestamp = parts[0].replace('t=',''); signature = parts[1]
            concatenated = f"{timestamp}.{payload.decode('utf-8')}"
            expected = hmac.new(WOMPI_EVENTS_KEY.encode(), concatenated.encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(signature, expected)
        except: pass
    expected = hmac.new(WOMPI_EVENTS_KEY.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_header, expected)

def enviar_notificacion_whatsapp(orden):
    try:
        productos_texto = "".join(
            f"• {p['nombre']} x{p['cantidad']} - ${p['precio']:,.0f} COP\n"
            for p in orden['products']
        )
        mensaje = (f"✨ *NUEVA COMPRA* ✨\n"
                   f"📅 {datetime.now(timezone.utc).strftime('%d/%m/%Y %H:%M:%S')} UTC\n"
                   f"💰 Total: ${orden['total']:,.0f} COP\n"
                   f"📦 {productos_texto}"
                   f"🆔 {orden['reference']}\n💛 Tejidos con alma")
        url = f"https://wa.me/{WHATSAPP_NUMBER}?text={urllib.parse.quote(mensaje)}"
        try: requests.get(url, timeout=5)
        except: pass
        return url
    except Exception as e:
        print(f"Error notificación: {e}"); return None

SYSTEM_PROMPT = """Eres el asistente virtual de Nicolle Sáenz, artesana de Madrid, Cundinamarca, Colombia.
Productos: manillas, collares, mochilas tejidas, bufandas, productos orgánicos, talleres, piedras y diseños personalizados.
Contacto: WhatsApp 301 596 7607, Instagram @nic0llesaenz.
Responde en español, cálido y breve (máx 2-3 párrafos). Usa emojis."""

# ============================================================
# RUTAS
# ============================================================
@app.route("/")
def index(): return render_template("index.html")
    
@app.route("/landing")
def landing():
    return render_template("landing.html")
    
@app.route('/logo.jpeg')
def serve_logo(): return send_file('logo.jpeg', mimetype='image/jpeg')

@app.route("/api/health")
def health(): return jsonify({"status": "ok"})

# ============================================================
# 👤 AUTENTICACIÓN (Login / Registro)
# ============================================================
@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    try:
        data = request.get_json(force=True) or {}
        name = sanitize_input((data.get("name") or "").strip(), 100)
        identificador = sanitize_input((data.get("email") or "").strip(), 190)
        password = data.get("password") or ""

        if len(name) < 2:
            return jsonify({"success": False, "error": "Ingresa tu nombre completo"}), 400
        if len(identificador) < 4:
            return jsonify({"success": False, "error": "Ingresa un correo o celular válido"}), 400
        if len(password) < 6:
            return jsonify({"success": False, "error": "La contraseña debe tener al menos 6 caracteres"}), 400

        if obtener_usuario_por_email(identificador):
            return jsonify({"success": False, "error": "Ya existe una cuenta con ese correo o celular"}), 409

        user_id = crear_usuario(name, identificador, password)
        if not user_id:
            return jsonify({"success": False, "error": "Ya existe una cuenta con ese correo o celular"}), 409

        session.clear()
        session["user_id"] = user_id
        session["user_name"] = name
        session.permanent = True

        return jsonify({
            "success": True,
            "token": secrets.token_hex(16),
            "user": {"name": name, "email": identificador.lower()}
        })
    except Exception as e:
        print(f"Error registro: {e}")
        return jsonify({"success": False, "error": "Error interno, intenta de nuevo"}), 500

@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    try:
        data = request.get_json(force=True) or {}
        identificador = sanitize_input((data.get("email") or "").strip(), 190)
        password = data.get("password") or ""

        if not identificador or not password:
            return jsonify({"success": False, "error": "Ingresa tu correo/celular y contraseña"}), 400

        usuario = obtener_usuario_por_email(identificador)
        if not usuario or not verify_password(password, usuario["salt"], usuario["password_hash"]):
            return jsonify({"success": False, "error": "Correo o contraseña incorrectos"}), 401

        session.clear()
        session["user_id"] = usuario["id"]
        session["user_name"] = usuario["name"]
        session.permanent = True

        return jsonify({
            "success": True,
            "token": secrets.token_hex(16),
            "user": {"name": usuario["name"], "email": usuario["email"]}
        })
    except Exception as e:
        print(f"Error login: {e}")
        return jsonify({"success": False, "error": "Error interno, intenta de nuevo"}), 500

@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.clear()
    return jsonify({"success": True})

@app.route("/api/auth/me", methods=["GET"])
def auth_me():
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"success": False, "error": "No autenticado"}), 401
    usuario = obtener_usuario_por_id(user_id)
    if not usuario:
        session.clear()
        return jsonify({"success": False, "error": "No autenticado"}), 401
    return jsonify({"success": True, "user": usuario})

# ============================================================
# ❤️ RUTAS DE FAVORITOS (requieren sesión iniciada)
# ============================================================
@app.route("/api/favorites", methods=["GET"])
@login_required
def get_favorites():
    try:
        favoritos = obtener_favoritos(session["user_id"])
        return jsonify({"success": True, "favorites": favoritos})
    except Exception as e:
        print(f"Error obteniendo favoritos: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/favorites/toggle", methods=["POST"])
@login_required
def toggle_favorite_route():
    try:
        data = request.get_json(force=True) or {}
        url = sanitize_input((data.get("url") or "").strip(), 500)
        nombre = sanitize_input((data.get("nombre") or "").strip(), 150)
        precio = data.get("precio", 0)
        if not url or not nombre:
            return jsonify({"success": False, "error": "Producto inválido"}), 400
        try:
            precio = int(precio)
        except (TypeError, ValueError):
            precio = 0
        accion = toggle_favorito(session["user_id"], url, nombre, precio)
        if accion is None:
            return jsonify({"success": False, "error": "Error interno"}), 500
        favoritos = obtener_favoritos(session["user_id"])
        return jsonify({"success": True, "action": accion, "favorites": favoritos})
    except Exception as e:
        print(f"Error toggle favorito: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data = request.get_json(force=True)
        message = sanitize_input(data.get("message",""), 500)
        if not message: return jsonify({"success":False,"response":"Mensaje vacío."}), 400
        response = requests.post(API_URL, headers=HEADERS, json={
            "model": MODEL,
            "messages": [{"role":"system","content":SYSTEM_PROMPT},{"role":"user","content":message}],
            "max_tokens": 600, "temperature": 0.7
        }, timeout=30)
        if response.status_code == 200:
            return jsonify({"success":True,"response":response.json()["choices"][0]["message"]["content"].strip()})
        return jsonify({"success":False,"response":"No pude responder. WhatsApp: 301 596 7607"})
    except Exception as e:
        print(f"Error chat: {e}"); return jsonify({"success":False,"response":"Error. Contacta por WhatsApp"}), 500

@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success":False,"error":"Servicio no válido"}), 400
    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    if not password or not hmac.compare_digest(
        hashlib.pbkdf2_hmac('sha256',password.encode(),PASSWORD_SALT.encode(),100000).hex(), PASSWORD_HASH):
        return jsonify({"success":False,"error":"Contraseña incorrecta"}), 401
    if "file" not in request.files: return jsonify({"success":False,"error":"No se recibió archivo"}), 400
    file = request.files["file"]
    if file.filename == "": return jsonify({"success":False,"error":"Archivo sin nombre"}), 400
    nombre_producto = request.form.get("nombre","")
    precio_producto = request.form.get("precio","")
    if not nombre_producto: return jsonify({"success":False,"error":"Nombre requerido"}), 400
    try:
        precio_producto = int(precio_producto)
        if precio_producto <= 0: raise ValueError
    except: return jsonify({"success":False,"error":"Precio inválido"}), 400
    ext = file.filename.rsplit(".",1)[-1].lower() if "." in file.filename else ""
    if ext not in {"jpg","jpeg","png","webp","gif"}:
        return jsonify({"success":False,"error":"Formato no permitido"}), 400
    file.seek(0, os.SEEK_END)
    if file.tell() > 10*1024*1024: return jsonify({"success":False,"error":"Máximo 10MB"}), 400
    file.seek(0)
    try:
        result = cloudinary.uploader.upload(file, folder=f"nicolle/{servicio}",
            transformation=[{"width":800,"height":800,"crop":"limit"}])
        sku = f"{servicio}-{uuid.uuid4().hex[:8]}"
        if guardar_producto_en_db(sku, nombre_producto, precio_producto, result["secure_url"], servicio, result["public_id"]):
            return jsonify({"success":True,"url":result["secure_url"],"public_id":result["public_id"],
                            "nombre":nombre_producto,"precio":precio_producto,"sku":sku})
        return jsonify({"success":False,"error":"Error guardando en base de datos"}), 500
    except Exception as e:
        print(f"Error: {e}"); return jsonify({"success":False,"error":str(e)}), 500

@app.route("/api/images/<servicio>", methods=["GET"])
def list_images(servicio):
    if servicio not in SERVICIOS_VALIDOS: return jsonify({"success":False,"images":[]}), 400
    productos = obtener_productos_por_categoria(servicio)
    images = [{"url":p["imagen_url"],"public_id":p["public_id"],"created":p["created_at"],
               "nombre":p["nombre"],"precio":p["precio"],"sku":p["sku"]} for p in productos]
    return jsonify({"success":True,"images":images})

@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id","")
        password  = data.get("password") or request.headers.get("X-Delete-Password")
        if not password or not hmac.compare_digest(
            hashlib.pbkdf2_hmac('sha256',password.encode(),PASSWORD_SALT.encode(),100000).hex(), PASSWORD_HASH):
            return jsonify({"success":False,"error":"Contraseña incorrecta"}), 401
        if not public_id.startswith("nicolle/") or ".." in public_id:
            return jsonify({"success":False,"error":"No autorizado"}), 403
        cloudinary.uploader.destroy(public_id)
        eliminar_producto_por_public_id(public_id)
        return jsonify({"success":True})
    except Exception as e:
        print(f"Error: {e}"); return jsonify({"success":False,"error":str(e)}), 500

# ============================================================
# ✅ PAGOS — checkout /p/ con public-key (precio visible de una vez)
# ============================================================
@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    try:
        data   = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])

        total_real, productos_validados, error = validar_y_recalcular_carrito(carrito)
        if error: return jsonify({"success":False,"error":error}), 400

        if abs(total_real - amount) > 0.01:
            print(f"⚠️ Precio manipulado: recibido={amount}, calculado={total_real}")
            return jsonify({"success":False,"error":"Monto inválido"}), 400

        referencia = f"NICOLLE-{int(time.time())}-{secrets.token_hex(4).upper()}"

        if not guardar_orden_pendiente(referencia, total_real, productos_validados, anonimizar_ip(get_real_ip())):
            return jsonify({"success":False,"error":"Error interno"}), 500

        # Wompi centavos: $25.000 COP → 2500000
        amount_in_cents = int(total_real) * 100

        payment_url = construir_url_wompi(
            amount_in_cents = amount_in_cents,
            reference       = referencia,
            redirect_url    = f"{SITE_URL}/payment-result"
        )

        print(f"✅ Pago: {referencia} | ${total_real:,.0f} COP | {amount_in_cents} cts")
        print(f"🔗 URL: {payment_url}")

        return jsonify({"success":True,"payment_url":payment_url,"reference":referencia})
    except Exception as e:
        print(f"Error: {e}"); return jsonify({"success":False,"error":"Error interno"}), 500

@app.route("/api/wompi-webhook", methods=["POST"])
def wompi_webhook():
    try:
        signature = request.headers.get('X-Signature') or request.headers.get('X-Event-Signature')
        payload   = request.get_data()
        if not verificar_firma_wompi(payload, signature):
            print("⚠️ Firma inválida"); return jsonify({"error":"Firma inválida"}), 401
        data        = request.get_json(force=True)
        transaction = data.get("data",{}).get("transaction",{})
        transaction_id = transaction.get("id")
        reference      = transaction.get("reference")
        status         = transaction.get("status")
        amount         = transaction.get("amount_in_cents",0) / 100
        if not reference: return jsonify({"error":"Referencia requerida"}), 400
        print(f"📡 Webhook: {reference} - {status}")
        if transaction_id and webhook_ya_procesado(transaction_id):
            return jsonify({"success":True,"message":"Already processed"}), 200
        if status == "APPROVED":
            pending = obtener_orden_pendiente(reference)
            if not pending: return jsonify({"error":"Order not found"}), 404
            if orden_ya_pagada(reference):
                eliminar_orden_pendiente(reference); marcar_webhook_procesado(transaction_id, reference)
                return jsonify({"success":True,"message":"Already paid"}), 200
            if abs(amount - pending['total']) > 0.01:
                print(f"⚠️ Monto no coincide: {amount} vs {pending['total']}")
                return jsonify({"error":"Amount mismatch"}), 400
            if guardar_orden_definitiva(reference,"paid",pending['total'],pending['products'],
                    transaction_id,transaction.get("payment_method_type"),pending['ip_client']):
                eliminar_orden_pendiente(reference); marcar_webhook_procesado(transaction_id, reference)
                enviar_notificacion_whatsapp({"reference":reference,"total":pending['total'],"products":pending['products']})
                print(f"✅ Pago confirmado: {reference}")
                return jsonify({"success":True,"message":"Order processed"}), 200
        if transaction_id: marcar_webhook_procesado(transaction_id, reference)
        return jsonify({"success":True}), 200
    except Exception as e:
        print(f"Error webhook: {e}"); return jsonify({"success":False,"error":str(e)}), 500

@app.route("/api/confirmar-pago", methods=["POST"])
def confirmar_pago():
    try:
        data      = request.get_json(force=True) or {}
        referencia = data.get("referencia","")
        if not referencia: return jsonify({"success":False,"message":"Referencia requerida"}), 400
        if orden_ya_pagada(referencia): return jsonify({"success":True,"message":"Orden ya pagada"}), 200
        if obtener_orden_pendiente(referencia):
            return jsonify({"success":False,"message":"Pago pendiente de confirmación por Wompi"}), 400
        return jsonify({"success":False,"message":"Orden no encontrada"}), 404
    except Exception as e:
        print(f"Error: {e}"); return jsonify({"success":False,"error":str(e)}), 500

@app.route("/payment-result")
def payment_result():
    return """<!DOCTYPE html><html><head><title>Gracias - Nicolle Sáenz</title>
    <style>
        body{font-family:'Cormorant Garamond',Georgia,serif;background:linear-gradient(135deg,#040d1e,#071528);color:#fdf5dc;min-height:100vh;display:flex;justify-content:center;align-items:center;text-align:center;margin:0;padding:20px}
        .card{background:rgba(11,31,58,.9);border:1px solid rgba(201,162,39,.3);border-radius:24px;padding:2rem;max-width:500px}
        h1{color:#c9a227;font-family:'Cinzel Decorative',serif}
        .btn{display:inline-block;margin-top:1.5rem;padding:0.8rem 2rem;background:linear-gradient(135deg,#c9a227,#9c6e1b);color:#040d1e;text-decoration:none;border-radius:40px}
        .loader{border:2px solid rgba(201,162,39,.3);border-top:2px solid #c9a227;border-radius:50%;width:30px;height:30px;animation:spin 1s linear infinite;margin:20px auto}
        @keyframes spin{0%{transform:rotate(0deg)}100%{transform:rotate(360deg)}}
    </style>
    <script>
        const ref=new URLSearchParams(window.location.search).get('reference');
        let attempts=0;
        function checkPayment(){
            attempts++;
            fetch('/api/confirmar-pago',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({referencia:ref})})
            .then(r=>r.json()).then(data=>{
                if(data.success){
                    document.getElementById('status').innerHTML='✅ ¡Tu pago ha sido confirmado!';
                    document.getElementById('loader').style.display='none';
                    try{localStorage.removeItem('carrito_nicolle');}catch(e){}
                    setTimeout(()=>window.location.href='/',3000);
                } else if(attempts<30){ setTimeout(checkPayment,2000);
                } else {
                    document.getElementById('status').innerHTML='⏳ Tu pago está siendo procesado. Recibirás confirmación por WhatsApp.';
                    document.getElementById('loader').style.display='none';
                }
            }).catch(()=>{if(attempts<30)setTimeout(checkPayment,2000);});
        }
        if(ref) checkPayment();
        else{document.getElementById('loader').style.display='none';document.getElementById('status').innerHTML='✅ ¡Gracias por tu compra!';}
    </script>
    </head><body><div class="card">
        <h1>✨ ¡Gracias por tu compra! ✨</h1>
        <div id="loader" class="loader"></div>
        <p id="status">Verificando el estado de tu pago...</p>
        <p>💛 Tejidos con alma, hechos a mano 💛</p>
        <a href="/" class="btn">← Volver a la tienda</a>
    </div></body></html>"""

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Servidor iniciando en puerto {port}")
    app.run(host="0.0.0.0", port=port, debug=False)
