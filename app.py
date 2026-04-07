import os
import secrets
import hashlib
import hmac
import time
import json
import urllib.parse
import re
from functools import wraps
from datetime import datetime, timedelta

import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from flask import Flask, request, jsonify, render_template, send_file, session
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
    raise ValueError(f"❌ Faltan variables de entorno: {', '.join(missing_vars)}")

# ============================================================
# CONSTANTES (TODAS DESDE ENTORNO)
# ============================================================

# HuggingFace
HF_TOKEN = os.getenv("HF_TOKEN")
MODEL = os.getenv("MODEL", "meta-llama/Llama-3.1-8B-Instruct")
API_URL = "https://router.huggingface.co/v1/chat/completions"
HEADERS = {
    "Authorization": f"Bearer {HF_TOKEN}",
    "Content-Type": "application/json"
}

# Cloudinary
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

# Contraseña para upload (PBKDF2)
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
WOMPI_PUBLIC_KEY = os.getenv("WOMPI_PUBLIC_KEY")
WOMPI_WEBHOOK_SECRET = os.getenv("WOMPI_WEBHOOK_SECRET")

# WhatsApp
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")

# PostgreSQL Neon
DATABASE_URL = os.getenv("DATABASE_URL")

# Servicios válidos
SERVICIOS_VALIDOS = [
    "manillas-pulseras",
    "collares-joyas",
    "mochilas-tejidas",
    "cuellos-bufandas",
    "productos-organicos",
    "talleres-creativos",
    "piedras-cristales",
    "disenos-personalizados"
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
            self.min_conn,
            self.max_conn,
            self.dsn,
            sslmode='require'
        )
        print(f"✅ PostgreSQL pool inicializado")
    
    def get_connection(self):
        return self._pool.getconn()
    
    def return_connection(self, conn):
        self._pool.putconn(conn)
    
    def close_all(self):
        if self._pool:
            self._pool.closeall()

db_pool = PostgreSQLPool(DATABASE_URL)
db_pool.init_pool()

# ============================================================
# INICIALIZAR BASE DE DATOS
# ============================================================

def init_database():
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            # Tabla de órdenes
            cur.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    reference TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    total INTEGER NOT NULL,
                    products JSONB NOT NULL,
                    customer_email TEXT,
                    customer_name TEXT,
                    transaction_id TEXT,
                    payment_method TEXT,
                    ip_client TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
                    session_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP
                )
            ''')
            
            # Tabla de webhooks procesados (prevenir replay attack)
            cur.execute('''
                CREATE TABLE IF NOT EXISTS processed_webhooks (
                    transaction_id TEXT PRIMARY KEY,
                    reference TEXT,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Índices
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_reference ON orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_reference ON pending_orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_expires ON pending_orders(expires_at)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_webhooks_transaction ON processed_webhooks(transaction_id)')
            
            conn.commit()
            print("✅ Base de datos PostgreSQL inicializada")
    except Exception as e:
        print(f"❌ Error inicializando DB: {e}")
        raise
    finally:
        db_pool.return_connection(conn)

init_database()

# ============================================================
# FUNCIONES DE BASE DE DATOS
# ============================================================

def guardar_orden_pendiente(reference, total, products, session_id, ip_client):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            expires_at = datetime.now() + timedelta(hours=24)
            cur.execute('''
                INSERT INTO pending_orders (reference, total, products, ip_client, session_id, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
            ''', (reference, total, json.dumps(products), ip_client, session_id, expires_at))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error guardando orden pendiente: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def obtener_orden_pendiente_por_referencia(reference):
    """Obtiene orden pendiente por referencia (sin session_id - para webhook)"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('''
                SELECT * FROM pending_orders 
                WHERE reference = %s AND expires_at > NOW()
            ''', (reference,))
            row = cur.fetchone()
            if row:
                return {
                    "reference": row["reference"],
                    "total": row["total"],
                    "products": json.loads(row["products"]),
                    "ip_client": row["ip_client"],
                    "session_id": row["session_id"]
                }
            return None
    except Exception as e:
        print(f"Error obteniendo orden pendiente: {e}")
        return None
    finally:
        db_pool.return_connection(conn)

def eliminar_orden_pendiente_por_referencia(reference):
    """Elimina orden pendiente por referencia"""
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE reference = %s', (reference,))
            conn.commit()
            return True
    except Exception as e:
        print(f"Error eliminando orden pendiente: {e}")
        return False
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
    except Exception as e:
        print(f"Error guardando orden definitiva: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def orden_ya_pagada(reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM orders WHERE reference = %s AND status = %s', (reference, 'paid'))
            return cur.fetchone() is not None
    except Exception as e:
        print(f"Error verificando orden pagada: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def webhook_ya_procesado(transaction_id):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM processed_webhooks WHERE transaction_id = %s', (transaction_id,))
            return cur.fetchone() is not None
    except Exception as e:
        print(f"Error verificando webhook: {e}")
        return False
    finally:
        db_pool.return_connection(conn)

def marcar_webhook_procesado(transaction_id, reference):
    conn = db_pool.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO processed_webhooks (transaction_id, reference) VALUES (%s, %s)', (transaction_id, reference))
            conn.commit()
    except Exception as e:
        print(f"Error marcando webhook: {e}")
    finally:
        db_pool.return_connection(conn)

# ============================================================
# FUNCIONES AUXILIARES
# ============================================================

def sanitize_input(text, max_length=500):
    if not text:
        return ""
    text = text[:max_length]
    text = re.sub(r'[<>]', '', text)
    return text.strip()

def enviar_notificacion_whatsapp(orden):
    try:
        productos_texto = ""
        for producto in orden['products']:
            precio_formateado = f"{producto['precio']:,.0f}".replace(",", ".")
            productos_texto += f"• {producto['nombre']} x{producto['cantidad']} - ${precio_formateado} COP\n"
        
        total_formateado = f"{orden['total']:,.0f}".replace(",", ".")
        
        fecha_formateada = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        
        mensaje = f"""✨ *NUEVA COMPRA EN TIENDA NICOLLE* ✨

📅 *Fecha:* {fecha_formateada}
💰 *Total:* ${total_formateado} COP

📦 *Productos comprados:*
{productos_texto}

🆔 *Referencia:* {orden['reference']}

💛 *Tejidos con alma, hechos a mano*"""
        
        mensaje_codificado = urllib.parse.quote(mensaje)
        whatsapp_url = f"https://wa.me/{WHATSAPP_NUMBER}?text={mensaje_codificado}"
        
        # Enviar notificación (opcional - hacer request)
        try:
            requests.get(whatsapp_url, timeout=5)
        except:
            pass
        
        print(f"🔔 NOTIFICACIÓN enviada para orden {orden['reference']}")
        return whatsapp_url
    except Exception as e:
        print(f"Error generando notificación: {e}")
        return None

def anonimizar_ip(ip):
    parts = ip.split('.')
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.{parts[2]}.0"
    return "0.0.0.0"

def verificar_firma_wompi(payload, signature):
    """Verifica la firma del webhook de Wompi"""
    if not WOMPI_EVENTS_KEY or not signature:
        return True  # Si no hay clave, no validar (solo en desarrollo)
    
    expected = hmac.new(WOMPI_EVENTS_KEY.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)

# ============================================================
# SISTEMA PROMPT
# ============================================================

SYSTEM_PROMPT = """Eres el asistente virtual de Nicolle Sáenz, artesana y tejedora de Madrid, Cundinamarca, Colombia.

Tu objetivo es ayudar a sus clientes y seguidores a conocer su trabajo, creaciones y servicios.

Nicolle es tejedora artesana en técnicas como macramé, crochet y mostacilla.

Sus productos y servicios son:
- Manillas y pulseras: tejidas en macramé, mostacilla y crochet.
- Collares y joyas: con cristales, piedras preciosas y metales.
- Mochilas tejidas: narrativa tejida donde el pensamiento toma forma.
- Cuellos y bufandas: abrigan los caminos.
- Productos orgánicos y de autocuidado.
- Talleres creativos para niños y adultos.
- Piedras y cristales.
- Diseños personalizados.

Contacto:
- WhatsApp: 301 596 7607
- Instagram: @nic0llesaenz
- Ubicación: Madrid, Cundinamarca, Colombia

Responde siempre en español, de forma cálida y breve (máximo 2-3 párrafos). Usa emojis ocasionalmente."""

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
    return jsonify({"status": "ok", "model": MODEL})

@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data = request.get_json(force=True)
        message = sanitize_input(data.get("message", "").strip(), 500)
        
        if not message:
            return jsonify({"success": False, "response": "Mensaje vacío."}), 400

        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": message}]

        payload = {
            "model": MODEL,
            "messages": messages,
            "max_tokens": 600,
            "temperature": 0.7,
            "stream": False
        }

        response = requests.post(API_URL, headers=HEADERS, json=payload, timeout=30)
        result = response.json()

        if "choices" in result and result["choices"]:
            reply = result["choices"][0]["message"]["content"].strip()
            return jsonify({"success": True, "response": reply})
        else:
            return jsonify({
                "success": False,
                "response": "🌿 No pude responder ahora. Contacta a Nicolle por WhatsApp: **301 596 7607**"
            })

    except requests.exceptions.Timeout:
        return jsonify({"success": False, "response": "⏳ El modelo tardó demasiado. Intenta de nuevo."}), 504
    except Exception as e:
        print(f"Error chat: {e}")
        return jsonify({"success": False, "response": "⚠️ Error. Intenta de nuevo."}), 500

@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400

    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    input_hash = hashlib.pbkdf2_hmac('sha256', password.encode() if password else b'', PASSWORD_SALT.encode(), 100000).hex()
    
    if not password or not hmac.compare_digest(input_hash, PASSWORD_HASH):
        return jsonify({"success": False, "error": "Contraseña incorrecta."}), 401

    if "file" not in request.files:
        return jsonify({"success": False, "error": "No se recibió archivo"}), 400

    file = request.files["file"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Archivo sin nombre"}), 400

    allowed = {"jpg", "jpeg", "png", "webp", "gif"}
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in allowed:
        return jsonify({"success": False, "error": "Formato no permitido"}), 400

    file.seek(0, os.SEEK_END)
    file_size = file.tell()
    file.seek(0)
    if file_size > 10 * 1024 * 1024:
        return jsonify({"success": False, "error": "El archivo no puede superar los 10MB"}), 400

    try:
        result = cloudinary.uploader.upload(
            file,
            folder=f"nicolle/{servicio}",
            use_filename=True,
            unique_filename=True,
            transformation=[{"width": 800, "height": 800, "crop": "limit", "quality": "auto:good"}]
        )
        return jsonify({
            "success": True,
            "url": result["secure_url"],
            "public_id": result["public_id"]
        })
    except Exception as e:
        print(f"Error Cloudinary upload: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/images/<servicio>", methods=["GET"])
def list_images(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "images": []}), 400
    try:
        result = cloudinary.api.resources(
            type="upload",
            prefix=f"nicolle/{servicio}/",
            max_results=50,
            resource_type="image"
        )
        images = [
            {"url": r["secure_url"], "public_id": r["public_id"], "created": r.get("created_at", "")}
            for r in result.get("resources", [])
        ]
        images.sort(key=lambda x: x["created"], reverse=True)
        return jsonify({"success": True, "images": images})
    except Exception as e:
        print(f"Error listar imágenes: {e}")
        return jsonify({"success": True, "images": []})

@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        password = data.get("password") or request.headers.get("X-Delete-Password")
        
        input_hash = hashlib.pbkdf2_hmac('sha256', password.encode() if password else b'', PASSWORD_SALT.encode(), 100000).hex()
        
        if not password or not hmac.compare_digest(input_hash, PASSWORD_HASH):
            return jsonify({"success": False, "error": "Contraseña incorrecta."}), 401
        
        if not public_id.startswith("nicolle/"):
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error eliminar imagen: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 WOMPI - PAGOS SEGUROS 🟢
# ============================================================

@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    try:
        data = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])
        
        if not isinstance(amount, (int, float)) or amount <= 0:
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        if not carrito or not isinstance(carrito, list):
            return jsonify({"success": False, "error": "Carrito inválido"}), 400
        
        referencia = f"NICOLLE-{int(time.time())}-{secrets.token_hex(4).upper()}"
        session_id = session.get('_id', secrets.token_hex(16))
        session['_id'] = session_id
        
        # Guardar en PostgreSQL
        if not guardar_orden_pendiente(referencia, amount, carrito, session_id, anonimizar_ip(request.remote_addr)):
            return jsonify({"success": False, "error": "Error interno"}), 500
        
        payment_url = f"{WOMPI_PAYMENT_LINK}?amount={int(amount)}&reference={referencia}&return_url={SITE_URL}/payment-result"
        
        print(f"✅ Pago creado: {referencia}")
        
        return jsonify({
            "success": True,
            "payment_url": payment_url,
            "reference": referencia
        })
        
    except Exception as e:
        print(f"Error crear pago: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

# ============================================================
# 🔴 WEBHOOK DE WOMPI (SIN DEPENDENCIA DE SESIÓN) 🔴
# ============================================================

@app.route("/api/wompi-webhook", methods=["POST"])
def wompi_webhook():
    """Webhook de Wompi - NO depende de sesión, usa referencia de la transacción"""
    try:
        # Verificar firma
        signature = request.headers.get('X-Signature') or request.headers.get('X-Event-Signature')
        payload = request.get_data()
        
        if WOMPI_EVENTS_KEY and signature:
            if not verificar_firma_wompi(payload, signature):
                print("⚠️ Firma inválida en webhook")
                return jsonify({"error": "Firma inválida"}), 401
        
        data = request.get_json(force=True)
        event = data.get("event")
        transaction = data.get("data", {}).get("transaction", {})
        
        transaction_id = transaction.get("id")
        reference = transaction.get("reference")
        status = transaction.get("status")
        amount = transaction.get("amount_in_cents", 0) / 100
        
        print(f"📡 Webhook: {event} | Ref: {reference} | Status: {status}")
        
        # Validar que tenga referencia
        if not reference:
            print("⚠️ Webhook sin referencia")
            return jsonify({"error": "Referencia requerida"}), 400
        
        # Prevenir replay attack
        if transaction_id and webhook_ya_procesado(transaction_id):
            print(f"⚠️ Webhook duplicado ignorado: {transaction_id}")
            return jsonify({"success": True, "message": "Already processed"}), 200
        
        # Solo procesar transacciones aprobadas
        if status == "APPROVED":
            # Buscar orden pendiente por referencia (sin sesión)
            pending_order = obtener_orden_pendiente_por_referencia(reference)
            
            if not pending_order:
                print(f"⚠️ Orden pendiente no encontrada: {reference}")
                return jsonify({"success": False, "error": "Order not found"}), 404
            
            # Verificar que no esté ya pagada
            if orden_ya_pagada(reference):
                print(f"ℹ️ Orden ya pagada: {reference}")
                marcar_webhook_procesado(transaction_id, reference)
                eliminar_orden_pendiente_por_referencia(reference)
                return jsonify({"success": True, "message": "Already paid"}), 200
            
            # Guardar orden definitiva
            if guardar_orden_definitiva(
                reference=reference,
                status="paid",
                total=pending_order['total'],
                products=pending_order['products'],
                transaction_id=transaction_id,
                payment_method=transaction.get("payment_method_type"),
                ip_client=pending_order['ip_client']
            ):
                # Eliminar orden pendiente
                eliminar_orden_pendiente_por_referencia(reference)
                
                # Marcar webhook como procesado
                if transaction_id:
                    marcar_webhook_procesado(transaction_id, reference)
                
                # Enviar notificación WhatsApp
                enviar_notificacion_whatsapp({
                    "reference": reference,
                    "total": pending_order['total'],
                    "products": pending_order['products']
                })
                
                print(f"✅ Pago confirmado vía webhook: {reference}")
                return jsonify({"success": True, "message": "Order processed"}), 200
            else:
                print(f"❌ Error guardando orden: {reference}")
                return jsonify({"success": False, "error": "Error saving order"}), 500
        
        # Marcar webhook como procesado (aunque no sea APPROVED)
        if transaction_id:
            marcar_webhook_procesado(transaction_id, reference)
        
        return jsonify({"success": True}), 200
        
    except Exception as e:
        print(f"❌ Error en webhook: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/confirmar-pago", methods=["POST"])
def confirmar_pago():
    """Endpoint alternativo para confirmación manual (fallback)"""
    try:
        data = request.get_json(force=True) or {}
        referencia = data.get("referencia", "")
        
        if not referencia:
            return jsonify({"success": False, "message": "Referencia requerida"}), 400
        
        # Buscar orden pendiente
        pending_order = obtener_orden_pendiente_por_referencia(referencia)
        
        if not pending_order:
            return jsonify({"success": False, "message": "No hay orden pendiente"}), 400
        
        # Verificar que no esté ya pagada
        if orden_ya_pagada(referencia):
            eliminar_orden_pendiente_por_referencia(referencia)
            return jsonify({"success": True, "message": "Orden ya estaba pagada"}), 200
        
        # Guardar orden
        if guardar_orden_definitiva(
            reference=referencia,
            status="paid",
            total=pending_order['total'],
            products=pending_order['products'],
            transaction_id=None,
            payment_method=None,
            ip_client=pending_order['ip_client']
        ):
            eliminar_orden_pendiente_por_referencia(referencia)
            enviar_notificacion_whatsapp({
                "reference": referencia,
                "total": pending_order['total'],
                "products": pending_order['products']
            })
            
            print(f"✅ Orden {referencia} confirmada manualmente")
            
            return jsonify({
                "success": True,
                "message": "Orden confirmada correctamente"
            })
        
        return jsonify({"success": False, "message": "Error guardando orden"}), 500
        
    except Exception as e:
        print(f"Error confirmar pago: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/payment-result")
def payment_result():
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>¡Gracias por tu compra! - Nicolle Sáenz</title>
        <style>
            body {
                font-family: 'Cormorant Garamond', Georgia, serif;
                background: linear-gradient(135deg, #040d1e 0%, #071528 100%);
                color: #fdf5dc;
                min-height: 100vh;
                display: flex;
                justify-content: center;
                align-items: center;
                text-align: center;
                margin: 0;
                padding: 20px;
            }
            .card {
                background: rgba(11,31,58,.9);
                border: 1px solid rgba(201,162,39,.3);
                border-radius: 24px;
                padding: 2rem;
                max-width: 500px;
                backdrop-filter: blur(10px);
            }
            h1 { color: #c9a227; font-family: 'Cinzel Decorative', serif; }
            .btn {
                display: inline-block;
                margin-top: 1.5rem;
                padding: 0.8rem 2rem;
                background: linear-gradient(135deg, #c9a227, #9c6e1b);
                color: #040d1e;
                text-decoration: none;
                border-radius: 40px;
                font-weight: bold;
            }
            .loader {
                border: 2px solid rgba(201,162,39,.3);
                border-top: 2px solid #c9a227;
                border-radius: 50%;
                width: 30px;
                height: 30px;
                animation: spin 1s linear infinite;
                margin: 20px auto;
            }
            @keyframes spin {
                0% { transform: rotate(0deg); }
                100% { transform: rotate(360deg); }
            }
        </style>
        <script>
            const urlParams = new URLSearchParams(window.location.search);
            const reference = urlParams.get('reference');
            
            if (reference) {
                fetch('/api/confirmar-pago', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({referencia: reference})
                }).then(() => {
                    try { localStorage.removeItem('carrito_nicolle'); } catch(e) {}
                }).catch(e => console.log('Error:', e));
            }
            
            setTimeout(function() { window.location.href = '/'; }, 3000);
        </script>
    </head>
    <body>
        <div class="card">
            <h1>✨ ¡Gracias por tu compra! ✨</h1>
            <p>Has adquirido una pieza única, <strong>hecha a mano con amor</strong>.</p>
            <p>Nicolle se pondrá en contacto contigo para confirmar los detalles de tu pedido.</p>
            <p>💛 <strong>Tejidos con alma, hechos a mano</strong> 💛</p>
            <p style="margin-top: 1rem; font-size: 0.8rem;">Serás redirigido en 3 segundos...</p>
            <a href="/" class="btn">← Volver ahora</a>
        </div>
    </body>
    </html>
    """

# ============================================================
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"🚀 Servidor iniciando en puerto {port}")
    app.run(host="0.0.0.0", port=port, debug=False)
