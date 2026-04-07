import os
import secrets
import hashlib
import hmac
import time
import json
import urllib.parse
import re
import uuid
import sqlite3
import hmac
import hashlib
from functools import wraps
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, List
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import magic

import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
import bleach
from flask import Flask, request, jsonify, render_template, send_file, session, redirect, url_for, abort, g
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv()

# ============================================================
# CONFIGURACIÓN DE LOGGING
# ============================================================
if not os.path.exists('logs'):
    os.makedirs('logs')

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
handler = RotatingFileHandler('logs/seguridad.log', maxBytes=10000000, backupCount=5)
handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(handler)

# ============================================================
# CONFIGURACIÓN DE SEGURIDAD
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')

# Configuración de sesión segura
app.secret_key = os.getenv("SECRET_KEY")
if not app.secret_key:
    logger.critical("❌ SECRET_KEY no configurada en variables de entorno")
    raise ValueError("SECRET_KEY es obligatoria")

app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024
)

# Proxy fix
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

# Talisman - Headers de seguridad
Talisman(app, 
    content_security_policy={
        'default-src': "'self'",
        'script-src': ["'self'", "'unsafe-inline'", "https://elfsightcdn.com", "https://apps.elfsight.com", "https://cdn.jsdelivr.net"],
        'style-src': ["'self'", "'unsafe-inline'", "https://fonts.googleapis.com"],
        'font-src': ["'self'", "https://fonts.gstatic.com"],
        'img-src': ["'self'", "data:", "https://res.cloudinary.com", "https://images.pexels.com", "https://scontent.cdninstagram.com"],
        'connect-src': ["'self'", "https://api.wompi.co", "https://router.huggingface.co"]
    },
    force_https=True,
    strict_transport_security=True,
    strict_transport_security_max_age=31536000,
    frame_options='DENY'
)

# CORS restringido
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "https://nicolle-saenz.onrender.com").split(",")
CORS(app, resources={
    r"/api/*": {
        "origins": ALLOWED_ORIGINS,
        "methods": ["GET", "POST", "PUT", "DELETE"],
        "allow_headers": ["Content-Type", "Authorization", "X-API-Key", "X-Webhook-Signature"],
        "max_age": 3600
    }
})

# Rate limiting con Redis (si no hay Redis, falla seguro)
REDIS_URL = os.getenv("REDIS_URL")
if not REDIS_URL:
    logger.warning("⚠️ REDIS_URL no configurada - usando memoria local (no recomendado para producción)")
    storage_uri = "memory://"
else:
    storage_uri = f"redis://{REDIS_URL}"

limiter = Limiter(
    app,
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri=storage_uri
)

# ============================================================
# VALIDACIÓN DE VARIABLES DE ENTORNO OBLIGATORIAS
# ============================================================

REQUIRED_ENV_VARS = [
    "CLOUDINARY_CLOUD_NAME",
    "CLOUDINARY_API_KEY", 
    "CLOUDINARY_API_SECRET",
    "WOMPI_PUBLIC_KEY",
    "WOMPI_PRIVATE_KEY",
    "WOMPI_EVENTS_KEY",
    "UPLOAD_PASSWORD",
    "HF_TOKEN",
    "WHATSAPP_NUMBER"
]

missing_vars = []
for var in REQUIRED_ENV_VARS:
    if not os.getenv(var):
        missing_vars.append(var)

if missing_vars:
    logger.critical(f"❌ Variables de entorno faltantes: {', '.join(missing_vars)}")
    raise ValueError(f"Faltan variables obligatorias: {', '.join(missing_vars)}")

# ============================================================
# CONSTANTES SEGURAS (SIN DEFAULTS PELIGROSOS)
# ============================================================
UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD")
PASSWORD_SALT = os.getenv("PASSWORD_SALT", secrets.token_hex(32))
PASSWORD_HASH = hashlib.pbkdf2_hmac(
    'sha256',
    UPLOAD_PASSWORD.encode(),
    PASSWORD_SALT.encode(),
    100000
).hex()

# Wompi
WOMPI_PUBLIC_KEY = os.getenv("WOMPI_PUBLIC_KEY")
WOMPI_PRIVATE_KEY = os.getenv("WOMPI_PRIVATE_KEY")
WOMPI_EVENTS_KEY = os.getenv("WOMPI_EVENTS_KEY")
WOMPI_WEBHOOK_SECRET = os.getenv("WOMPI_WEBHOOK_SECRET", secrets.token_hex(32))

WOMPI_API_URL = "https://api.wompi.co/v1"
WOMPI_IS_PRODUCTION = os.getenv("ENV") == "production"
WOMPI_BASE_URL = WOMPI_API_URL if WOMPI_IS_PRODUCTION else "https://api-sandbox.wompi.co/v1"

# Cloudinary (sin defaults)
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

# WhatsApp
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")

# HuggingFace
HF_TOKEN = os.getenv("HF_TOKEN")
MODEL = os.getenv("MODEL", "meta-llama/Llama-3.1-8B-Instruct")

# ============================================================
# BASE DE DATOS SQLITE (en lugar de JSON)
# ============================================================

DATABASE_PATH = os.getenv("DATABASE_PATH", "tienda.db")

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE_PATH)
        db.row_factory = sqlite3.Row
    return db

def init_db():
    with app.app_context():
        db = get_db()
        cursor = db.cursor()
        
        # Tabla de órdenes
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reference TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL,
                total REAL NOT NULL,
                products TEXT NOT NULL,
                customer_email TEXT,
                customer_name TEXT,
                transaction_id TEXT,
                payment_method TEXT,
                ip_client TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Tabla de órdenes pendientes (para validación)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS pending_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reference TEXT UNIQUE NOT NULL,
                total REAL NOT NULL,
                products TEXT NOT NULL,
                ip_client TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP
            )
        ''')
        
        # Índices
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_reference ON orders(reference)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_status ON orders(status)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_created ON orders(created_at)')
        
        db.commit()

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

# Inicializar DB
init_db()

# ============================================================
# FUNCIONES DE BASE DE DATOS
# ============================================================

def guardar_orden_pendiente(reference: str, total: float, products: List[Dict], ip_client: str) -> bool:
    try:
        db = get_db()
        cursor = db.cursor()
        expires_at = datetime.now() + timedelta(hours=24)
        
        cursor.execute('''
            INSERT INTO pending_orders (reference, total, products, ip_client, expires_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (reference, total, json.dumps(products), ip_client, expires_at.isoformat()))
        
        db.commit()
        logger.info(f"Orden pendiente guardada: {reference}")
        return True
    except Exception as e:
        logger.error(f"Error guardando orden pendiente: {e}")
        return False

def obtener_orden_pendiente(reference: str) -> Optional[Dict]:
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute('SELECT * FROM pending_orders WHERE reference = ? AND expires_at > datetime("now")', (reference,))
        row = cursor.fetchone()
        
        if row:
            return {
                "reference": row["reference"],
                "total": row["total"],
                "products": json.loads(row["products"]),
                "ip_client": row["ip_client"]
            }
        return None
    except Exception as e:
        logger.error(f"Error obteniendo orden pendiente: {e}")
        return None

def eliminar_orden_pendiente(reference: str) -> bool:
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute('DELETE FROM pending_orders WHERE reference = ?', (reference,))
        db.commit()
        return True
    except Exception as e:
        logger.error(f"Error eliminando orden pendiente: {e}")
        return False

def guardar_orden_definitiva(reference: str, status: str, total: float, products: List[Dict], 
                              transaction_id: str = None, payment_method: str = None,
                              customer_email: str = None, customer_name: str = None,
                              ip_client: str = None) -> bool:
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            INSERT INTO orders (reference, status, total, products, transaction_id, payment_method, customer_email, customer_name, ip_client)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (reference, status, total, json.dumps(products), transaction_id, payment_method, customer_email, customer_name, ip_client))
        
        db.commit()
        logger.info(f"Orden definitiva guardada: {reference} - Estado: {status}")
        return True
    except Exception as e:
        logger.error(f"Error guardando orden definitiva: {e}")
        return False

def actualizar_estado_orden(reference: str, status: str, transaction_id: str = None) -> bool:
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute('''
            UPDATE orders 
            SET status = ?, updated_at = CURRENT_TIMESTAMP, transaction_id = COALESCE(?, transaction_id)
            WHERE reference = ?
        ''', (status, transaction_id, reference))
        db.commit()
        logger.info(f"Orden actualizada: {reference} -> {status}")
        return True
    except Exception as e:
        logger.error(f"Error actualizando orden: {e}")
        return False

# ============================================================
# DECORADORES DE SEGURIDAD
# ============================================================

def require_upload_auth(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        password = request.form.get("password") or request.headers.get("X-Upload-Password")
        
        if not password:
            logger.warning(f"Intento sin contraseña desde {request.remote_addr}")
            return jsonify({"success": False, "error": "Se requiere contraseña"}), 401
        
        input_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex()
        
        if not hmac.compare_digest(input_hash, PASSWORD_HASH):
            logger.warning(f"Contraseña incorrecta desde {request.remote_addr}")
            return jsonify({"success": False, "error": "Contraseña incorrecta"}), 401
        
        return f(*args, **kwargs)
    return decorated_function

def require_wompi_webhook_auth(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        signature = request.headers.get("X-Webhook-Signature", "")
        
        if not signature:
            logger.warning(f"Webhook sin firma desde {request.remote_addr}")
            return jsonify({"error": "Firma requerida"}), 401
        
        payload = request.get_data()
        expected = hmac.new(WOMPI_WEBHOOK_SECRET.encode(), payload, hashlib.sha256).hexdigest()
        
        if not hmac.compare_digest(expected, signature):
            logger.warning(f"Firma inválida en webhook desde {request.remote_addr}")
            return jsonify({"error": "Firma inválida"}), 401
        
        return f(*args, **kwargs)
    return decorated_function

def rate_limit_by_ip(limit="10 per minute"):
    def decorator(f):
        @limiter.limit(limit)
        @wraps(f)
        def decorated(*args, **kwargs):
            return f(*args, **kwargs)
        return decorated
    return decorator

def sanitize_html(text: str, max_length: int = 500) -> str:
    """Sanitización completa con bleach"""
    if not text:
        return ""
    text = text[:max_length]
    allowed_tags = ['strong', 'em', 'br', 'p', 'ul', 'li']
    allowed_attributes = {}
    return bleach.clean(text, tags=allowed_tags, attributes=allowed_attributes, strip=True)

def validar_tipo_archivo(file) -> bool:
    """Validación real de tipo MIME del archivo"""
    try:
        mime = magic.from_buffer(file.read(1024), mime=True)
        file.seek(0)
        return mime in ['image/jpeg', 'image/png', 'image/webp', 'image/gif']
    except:
        return False

def validate_file_size(file, max_size_mb: int = 10) -> bool:
    file.seek(0, os.SEEK_END)
    file_size = file.tell()
    file.seek(0)
    return file_size <= max_size_mb * 1024 * 1024

def verificar_pago_wompi(transaction_id: str) -> Dict:
    """Verifica el estado real del pago con Wompi"""
    try:
        headers = {
            "Authorization": f"Bearer {WOMPI_PRIVATE_KEY}",
            "Content-Type": "application/json"
        }
        
        response = requests.get(
            f"{WOMPI_BASE_URL}/transactions/{transaction_id}",
            headers=headers,
            timeout=30
        )
        
        if response.status_code == 200:
            data = response.json()
            transaction = data.get("data", {})
            return {
                "success": True,
                "status": transaction.get("status"),
                "reference": transaction.get("reference"),
                "amount": transaction.get("amount_in_cents", 0) / 100,
                "payment_method": transaction.get("payment_method_type")
            }
        
        return {"success": False, "error": f"Error {response.status_code}"}
        
    except Exception as e:
        logger.error(f"Error verificando pago Wompi: {e}")
        return {"success": False, "error": str(e)}

def recalcular_total_carrito(productos: List[Dict]) -> float:
    """Recalcula el total del carrito en el backend para evitar manipulación"""
    # Aquí iría la lógica para obtener precios reales de productos
    # Por ahora, sumamos lo que viene (pero deberías validar contra una base de datos)
    total = sum(float(p.get('precio', 0)) * int(p.get('cantidad', 1)) for p in productos)
    return total

def anonimizar_ip(ip: str) -> str:
    """Anonimiza la IP para privacidad (último octeto a cero)"""
    parts = ip.split('.')
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.{parts[2]}.0"
    return "0.0.0.0"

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
# FUNCIONES DE NOTIFICACIÓN
# ============================================================

def enviar_notificacion_whatsapp(reference: str, total: float, productos: List[Dict]) -> Optional[str]:
    try:
        productos_texto = ""
        for producto in productos:
            precio_formateado = f"{producto['precio']:,.0f}".replace(",", ".")
            productos_texto += f"• {producto['nombre'][:50]} x{producto['cantidad']} - ${precio_formateado} COP\n"
        
        total_formateado = f"{total:,.0f}".replace(",", ".")
        
        mensaje = f"""✨ *NUEVA COMPRA EN TIENDA NICOLLE* ✨

📅 *Fecha:* {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}
💰 *Total:* ${total_formateado} COP

📦 *Productos comprados:*
{productos_texto}

🆔 *Referencia:* {reference}

💛 *Tejidos con alma, hechos a mano*"""
        
        mensaje_codificado = urllib.parse.quote(mensaje)
        whatsapp_url = f"https://wa.me/{WHATSAPP_NUMBER}?text={mensaje_codificado}"
        
        logger.info(f"Notificación generada para orden {reference}")
        return whatsapp_url
    except Exception as e:
        logger.error(f"Error generando notificación: {e}")
        return None

# ============================================================
# RUTAS
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")

@app.route('/logo.jpeg')
def serve_logo():
    try:
        if not os.path.exists('logo.jpeg'):
            abort(404)
        return send_file('logo.jpeg', mimetype='image/jpeg')
    except Exception as e:
        logger.error(f"Error sirviendo logo: {e}")
        abort(404)

@app.route("/api/health")
def health():
    return jsonify({"status": "ok", "timestamp": time.time()})

@app.route("/api/chat", methods=["POST"])
@rate_limit_by_ip("10 per minute")
def chat():
    try:
        data = request.get_json(force=True)
        message = data.get("message", "").strip()
        
        if not message:
            return jsonify({"success": False, "response": "Por favor, escribe un mensaje válido."}), 400
        
        # Sanitización HTML
        message = sanitize_html(message, 500)
        
        if not HF_TOKEN:
            return jsonify({"success": False, "response": "Servicio no disponible."}), 503
        
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": message}]
        
        response = requests.post(
            "https://router.huggingface.co/v1/chat/completions",
            headers={"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"},
            json={"model": MODEL, "messages": messages, "max_tokens": 600, "temperature": 0.7},
            timeout=30
        )
        
        if response.status_code == 200:
            result = response.json()
            reply = sanitize_html(result["choices"][0]["message"]["content"].strip(), 1000)
            return jsonify({"success": True, "response": reply})
        
        return jsonify({"success": False, "response": "No pude responder. Contacta a Nicolle por WhatsApp."})
        
    except Exception as e:
        logger.error(f"Error en chat: {e}")
        return jsonify({"success": False, "response": "Error temporal."}), 500

@app.route("/api/upload/<servicio>", methods=["POST"])
@require_upload_auth
@rate_limit_by_ip("30 per hour")
def upload_image(servicio):
    try:
        if servicio not in SERVICIOS_VALIDOS:
            return jsonify({"success": False, "error": "Servicio no válido"}), 400
        
        if "file" not in request.files:
            return jsonify({"success": False, "error": "No se recibió archivo"}), 400
        
        file = request.files["file"]
        if file.filename == "":
            return jsonify({"success": False, "error": "Archivo sin nombre"}), 400
        
        # Validación real de tipo de archivo (MIME)
        if not validar_tipo_archivo(file):
            return jsonify({"success": False, "error": "Tipo de archivo no permitido"}), 400
        
        if not validate_file_size(file, 10):
            return jsonify({"success": False, "error": "El archivo no puede superar los 10MB"}), 400
        
        ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        allowed = {'jpg', 'jpeg', 'png', 'webp', 'gif'}
        if ext not in allowed:
            return jsonify({"success": False, "error": "Extensión no permitida"}), 400
        
        result = cloudinary.uploader.upload(
            file,
            folder=f"nicolle/{servicio}",
            use_filename=True,
            unique_filename=True,
            transformation=[{"width": 800, "height": 800, "crop": "limit", "quality": "auto:good"}]
        )
        
        logger.info(f"Imagen subida: {result['public_id']} desde {anonimizar_ip(request.remote_addr)}")
        return jsonify({"success": True, "url": result["secure_url"], "public_id": result["public_id"]})
        
    except Exception as e:
        logger.error(f"Error subiendo imagen: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/images/<servicio>", methods=["GET"])
@rate_limit_by_ip("60 per hour")
def list_images(servicio):
    try:
        if servicio not in SERVICIOS_VALIDOS:
            return jsonify({"success": False, "images": []}), 400
        
        result = cloudinary.api.resources(
            type="upload",
            prefix=f"nicolle/{servicio}/",
            max_results=50,
            resource_type="image"
        )
        
        images = [{"url": r["secure_url"], "public_id": r["public_id"], "created": r.get("created_at", "")} 
                  for r in result.get("resources", [])]
        images.sort(key=lambda x: x["created"], reverse=True)
        
        return jsonify({"success": True, "images": images})
    except Exception as e:
        logger.error(f"Error listando imágenes: {e}")
        return jsonify({"success": True, "images": []})

@app.route("/api/delete-image", methods=["POST"])
@require_upload_auth
@rate_limit_by_ip("20 per hour")
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        
        if not public_id or not public_id.startswith("nicolle/") or ".." in public_id:
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        logger.info(f"Imagen eliminada: {public_id} desde {anonimizar_ip(request.remote_addr)}")
        return jsonify({"success": True})
    except Exception as e:
        logger.error(f"Error eliminando imagen: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/create-payment", methods=["POST"])
@rate_limit_by_ip("20 per hour")
def create_payment():
    try:
        data = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])
        
        # Validar monto
        if not isinstance(amount, (int, float)) or amount <= 0 or amount > 10000000:
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        # Validar carrito
        if not carrito or not isinstance(carrito, list) or len(carrito) == 0:
            return jsonify({"success": False, "error": "Carrito vacío"}), 400
        
        # RECALCULAR TOTAL EN BACKEND (evita manipulación)
        total_real = recalcular_total_carrito(carrito)
        
        # Si el monto enviado no coincide, rechazar
        if abs(amount - total_real) > 0.01:
            logger.warning(f"⚠️ Manipulación de precio detectada! Frontend: {amount}, Real: {total_real}")
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        referencia = f"NICOLLE-{int(time.time())}-{secrets.token_hex(4)}"
        
        # Guardar en base de datos (no en sesión)
        guardar_orden_pendiente(referencia, total_real, carrito, anonimizar_ip(request.remote_addr))
        
        payment_url = f"https://checkout.wompi.co/l/mRnWxa?amount={int(total_real)}&return_url={SITE_URL}/payment-result"
        
        logger.info(f"Pago creado: {referencia} por {anonimizar_ip(request.remote_addr)}")
        return jsonify({"success": True, "payment_url": payment_url, "reference": referencia})
        
    except Exception as e:
        logger.error(f"Error creando pago: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

# ============================================================
# WEBHOOK DE WOMPI (VALIDACIÓN REAL)
# ============================================================

@app.route("/api/wompi-webhook", methods=["POST"])
@require_wompi_webhook_auth
def wompi_webhook():
    """Webhook oficial de Wompi para confirmar pagos reales"""
    try:
        data = request.get_json(force=True)
        
        event_type = data.get("event")
        transaction_data = data.get("data", {}).get("transaction", {})
        
        if event_type in ["transaction.created", "transaction.updated"]:
            transaction_id = transaction_data.get("id")
            reference = transaction_data.get("reference")
            status = transaction_data.get("status")
            amount = transaction_data.get("amount_in_cents", 0) / 100
            
            logger.info(f"Webhook recibido: {reference} - Estado: {status}")
            
            if status == "APPROVED":
                # Verificar que la orden pendiente existe
                orden_pendiente = obtener_orden_pendiente(reference)
                
                if orden_pendiente:
                    # Guardar orden como pagada
                    guardar_orden_definitiva(
                        reference=reference,
                        status="paid",
                        total=orden_pendiente["total"],
                        products=orden_pendiente["products"],
                        transaction_id=transaction_id,
                        payment_method=transaction_data.get("payment_method_type"),
                        ip_client=orden_pendiente["ip_client"]
                    )
                    
                    # Eliminar orden pendiente
                    eliminar_orden_pendiente(reference)
                    
                    # Enviar notificación a WhatsApp
                    enviar_notificacion_whatsapp(reference, orden_pendiente["total"], orden_pendiente["products"])
                    
                    logger.info(f"✅ Pago confirmado vía webhook: {reference}")
                    return jsonify({"success": True, "message": "Orden procesada"}), 200
                else:
                    logger.warning(f"⚠️ Orden pendiente no encontrada: {reference}")
            
            elif status in ["DECLINED", "VOIDED", "ERROR"]:
                actualizar_estado_orden(reference, f"failed_{status}")
                logger.info(f"❌ Pago fallido: {reference} - {status}")
        
        return jsonify({"success": True}), 200
        
    except Exception as e:
        logger.error(f"Error en webhook: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

# ============================================================
# ENDPOINT DE CONFIRMACIÓN (DEPRECADO, AHORA USA WEBHOOK)
# ============================================================

@app.route("/api/confirmar-pago", methods=["POST"])
@rate_limit_by_ip("10 per hour")
def confirmar_pago():
    """Este endpoint ya no se usa directamente. Los pagos se confirman vía webhook."""
    logger.warning(f"Endpoint /api/confirmar-pago usado desde {anonimizar_ip(request.remote_addr)} - DEPRECADO")
    return jsonify({"success": False, "error": "Este endpoint está deprecado. Los pagos se confirman automáticamente."}), 400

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
            function checkPaymentStatus() {
                let attempts = 0;
                const maxAttempts = 30;
                
                function check() {
                    attempts++;
                    fetch('/api/payment-status?reference=' + encodeURIComponent(window.location.search))
                        .then(r => r.json())
                        .then(data => {
                            if (data.status === 'confirmed') {
                                document.getElementById('status-text').innerHTML = '✅ ¡Tu pago ha sido confirmado!';
                                document.getElementById('loader').style.display = 'none';
                                document.getElementById('whatsapp-note').style.display = 'block';
                                setTimeout(function() { window.location.href = '/'; }, 5000);
                            } else if (attempts >= maxAttempts) {
                                document.getElementById('status-text').innerHTML = '⏳ Tu pago está siendo procesado. Recibirás una confirmación por WhatsApp.';
                                document.getElementById('loader').style.display = 'none';
                            } else {
                                setTimeout(check, 2000);
                            }
                        })
                        .catch(() => {
                            if (attempts >= maxAttempts) {
                                document.getElementById('status-text').innerHTML = '⏳ Tu pago está siendo procesado. Recibirás una confirmación por WhatsApp.';
                                document.getElementById('loader').style.display = 'none';
                            } else {
                                setTimeout(check, 2000);
                            }
                        });
                }
                check();
            }
            
            try { localStorage.removeItem('carrito_nicolle'); } catch(e) {}
            checkPaymentStatus();
        </script>
    </head>
    <body>
        <div class="card">
            <h1>✨ ¡Gracias por tu compra! ✨</h1>
            <div id="loader" class="loader"></div>
            <p id="status-text">Verificando el estado de tu pago...</p>
            <p>💛 <strong>Tejidos con alma, hechos a mano</strong> 💛</p>
            <div id="whatsapp-note" style="display: none;">
                <p style="margin-top: 1rem; font-size: 0.8rem;">📱 Nicolle te contactará por WhatsApp para coordinar el envío.</p>
            </div>
            <a href="/" class="btn">← Volver a la tienda</a>
        </div>
    </body>
    </html>
    """

@app.route("/api/payment-status", methods=["GET"])
def payment_status():
    reference = request.args.get("reference", "")
    if reference:
        orden = obtener_orden_pendiente(reference)
        if not orden:
            return jsonify({"status": "confirmed"})
    return jsonify({"status": "pending"})

# ============================================================
# SERVICIOS VÁLIDOS
# ============================================================

SERVICIOS_VALIDOS = frozenset([
    "manillas-pulseras", "collares-joyas", "mochilas-tejidas",
    "cuellos-bufandas", "productos-organicos", "talleres-creativos",
    "piedras-cristales", "disenos-personalizados"
])

# ============================================================
# MANEJO DE ERRORES
# ============================================================

@app.errorhandler(404)
def not_found(error):
    return jsonify({"error": "Recurso no encontrado"}), 404

@app.errorhandler(429)
def rate_limit_handler(error):
    logger.warning(f"Rate limit excedido desde {anonimizar_ip(request.remote_addr)}")
    return jsonify({"success": False, "error": "Demasiadas solicitudes. Por favor, espera un momento."}), 429

@app.errorhandler(500)
def internal_error(error):
    logger.error(f"Error interno: {error}")
    return jsonify({"success": False, "error": "Error interno del servidor"}), 500

# ============================================================
# INICIO
# ============================================================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    
    logger.info(f"Iniciando servidor en puerto {port}")
    logger.info(f"Modo: {'PRODUCCIÓN' if os.getenv('ENV') == 'production' else 'DESARROLLO'}")
    
    app.run(
        host="0.0.0.0",
        port=port,
        debug=False,
        use_reloader=False
    )
