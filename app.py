import os
import secrets
import hashlib
import hmac
import time
import json
import urllib.parse
import re
import uuid
from functools import wraps
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List
import logging
from logging.handlers import RotatingFileHandler
import base64
from threading import Lock
import gzip
from io import BytesIO
from collections import defaultdict
from contextlib import contextmanager
import ipaddress
from concurrent.futures import ThreadPoolExecutor

import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
import bleach
from flask import Flask, request, jsonify, render_template, send_file, session, g, abort
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFProtect
from flask_caching import Cache
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration
import psycopg2
import psycopg2.extras
from psycopg2.pool import SimpleConnectionPool
from psycopg2.extras import Json
from urllib3.util.retry import Retry
from requests.adapters import HTTPAdapter

# Cargar variables de entorno
load_dotenv()

# ============================================================
# SENTRY - MONITOREO DE ERRORES
# ============================================================
SENTRY_DSN = os.getenv("SENTRY_DSN")
if SENTRY_DSN:
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[FlaskIntegration()],
        traces_sample_rate=0.1,
        environment=os.getenv("ENV", "development")
    )
    logger.info("Sentry inicializado")

# ============================================================
# CONFIGURACIÓN DE LOGGING ESTRUCTURADO
# ============================================================
if not os.path.exists('logs'):
    os.makedirs('logs')

class StructuredLogger:
    def __init__(self, name):
        self.logger = logging.getLogger(name)
        self.logger.setLevel(logging.INFO)
        
        handler = RotatingFileHandler('logs/seguridad.log', maxBytes=10000000, backupCount=5)
        
        # Formato JSON para logs estructurados
        class JsonFormatter(logging.Formatter):
            def format(self, record):
                log_entry = {
                    "timestamp": datetime.now().isoformat(),
                    "level": record.levelname,
                    "name": record.name,
                    "message": record.getMessage(),
                }
                if hasattr(record, 'extra_data'):
                    log_entry["extra"] = record.extra_data
                return json.dumps(log_entry)
        
        handler.setFormatter(JsonFormatter())
        self.logger.addHandler(handler)
        
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
        self.logger.addHandler(console)
    
    def info(self, message, extra=None):
        if extra:
            safe_extra = {k: v for k, v in extra.items() if k not in ['token', 'password', 'signature', 'headers', 'payload']}
            self.logger.info(message, extra={'extra_data': safe_extra})
        else:
            self.logger.info(message)
    
    def warning(self, message, extra=None):
        if extra:
            safe_extra = {k: v for k, v in extra.items() if k not in ['token', 'password', 'signature', 'headers', 'payload']}
            self.logger.warning(message, extra={'extra_data': safe_extra})
        else:
            self.logger.warning(message)
    
    def error(self, message, extra=None):
        if extra:
            safe_extra = {k: v for k, v in extra.items() if k not in ['token', 'password', 'signature', 'headers', 'payload']}
            self.logger.error(message, extra={'extra_data': safe_extra})
        else:
            self.logger.error(message)

logger = StructuredLogger(__name__)

# ============================================================
# CONFIGURACIÓN DE SEGURIDAD
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')

ENV = os.getenv("ENV", "development")
IS_PRODUCTION = ENV == "production"

# ============================================================
# VALIDACIÓN DE VARIABLES DE ENTORNO EN PRODUCCIÓN
# ============================================================

def validate_env_vars():
    required_vars = {
        "SECRET_KEY": "SECRET_KEY es obligatoria en producción",
        "PASSWORD_SALT": "PASSWORD_SALT es obligatoria en producción",
        "UPLOAD_PASSWORD": "UPLOAD_PASSWORD es obligatoria en producción",
        "WOMPI_WEBHOOK_SECRET": "WOMPI_WEBHOOK_SECRET es obligatoria",
        "WOMPI_PUBLIC_KEY": "WOMPI_PUBLIC_KEY es obligatoria",
        "WOMPI_PRIVATE_KEY": "WOMPI_PRIVATE_KEY es obligatoria",
        "WOMPI_EVENTS_KEY": "WOMPI_EVENTS_KEY es obligatoria",
        "CLOUDINARY_CLOUD_NAME": "Cloudinary credentials obligatorias",
        "CLOUDINARY_API_KEY": "Cloudinary credentials obligatorias",
        "CLOUDINARY_API_SECRET": "Cloudinary credentials obligatorias",
        "HF_TOKEN": "HF_TOKEN es obligatoria",
        "WHATSAPP_NUMBER": "WHATSAPP_NUMBER es obligatoria",
        "DATABASE_URL": "DATABASE_URL (PostgreSQL) es obligatoria",
    }
    
    missing = []
    for var, msg in required_vars.items():
        if not os.getenv(var):
            missing.append(f"{var}: {msg}")
    
    if missing:
        for msg in missing:
            logger.error(msg)
        raise ValueError("\n".join(missing))

if IS_PRODUCTION:
    validate_env_vars()
    app.secret_key = os.getenv("SECRET_KEY")
else:
    app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(32))

# CSRF Protection
csrf = CSRFProtect()
csrf.init_app(app)

# Configuración de sesión con cookies endurecidas
app.config.update(
    SESSION_COOKIE_SECURE=IS_PRODUCTION,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Strict',  # Strict para máxima seguridad
    PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,  # 10MB
    WTF_CSRF_ENABLED=IS_PRODUCTION,
    WTF_CSRF_SSL_STRICT=True,
    WTF_CSRF_TIME_LIMIT=3600
)

# Proxy Fix (para IP real detrás de proxies)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Talisman - Headers de seguridad
Talisman(app, 
    content_security_policy={
        'default-src': "'self'",
        'script-src': ["'self'", "https://elfsightcdn.com", "https://apps.elfsight.com", "https://cdn.jsdelivr.net"],
        'style-src': ["'self'", "'unsafe-inline'", "https://fonts.googleapis.com"],
        'font-src': ["'self'", "https://fonts.gstatic.com"],
        'img-src': ["'self'", "data:", "https://res.cloudinary.com", "https://images.pexels.com", "https://scontent.cdninstagram.com"],
        'connect-src': ["'self'", "https://api.wompi.co", "https://router.huggingface.co"]
    },
    force_https=IS_PRODUCTION,
    strict_transport_security=IS_PRODUCTION,
    strict_transport_security_max_age=31536000,
    frame_options='DENY'
)

ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "https://nicolle-saenz.onrender.com").split(",")
CORS(app, resources={
    r"/api/*": {
        "origins": ALLOWED_ORIGINS,
        "methods": ["GET", "POST", "PUT", "DELETE"],
        "allow_headers": ["Content-Type", "Authorization", "X-API-Key", "X-Signature", "X-Event-Signature", "X-CSRFToken"],
        "max_age": 3600
    }
})

# Cache con Redis
REDIS_URL = os.getenv("REDIS_URL")
if REDIS_URL:
    app.config['CACHE_TYPE'] = 'redis'
    app.config['CACHE_REDIS_URL'] = REDIS_URL
else:
    app.config['CACHE_TYPE'] = 'simple'
cache = Cache(app)

# Rate limiting más estricto
limiter = Limiter(
    app,
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri=f"redis://{REDIS_URL}" if REDIS_URL else "memory://"
)

# Thread pool para tareas asíncronas
executor = ThreadPoolExecutor(max_workers=4)

# Session con retry para requests externos
def get_requests_session():
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=20)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session

requests_session = get_requests_session()

# ============================================================
# POSTGRESQL CONNECTION POOL
# ============================================================
DATABASE_URL = os.getenv("DATABASE_URL")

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
        logger.info("PostgreSQL connection pool initialized", extra={"min": self.min_conn, "max": self.max_conn})
    
    @contextmanager
    def get_connection(self):
        conn = None
        try:
            conn = self._pool.getconn()
            yield conn
            conn.commit()
        except Exception as e:
            if conn:
                conn.rollback()
            raise e
        finally:
            if conn:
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
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            # Tabla de productos
            cur.execute('''
                CREATE TABLE IF NOT EXISTS productos (
                    sku TEXT PRIMARY KEY,
                    nombre TEXT NOT NULL,
                    precio INTEGER NOT NULL,
                    stock INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Tabla de órdenes
            cur.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    reference TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL,
                    total INTEGER NOT NULL,
                    products JSONB NOT NULL,
                    customer_email TEXT,
                    customer_name TEXT,
                    transaction_id TEXT UNIQUE,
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
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP
                )
            ''')
            
            # Tabla de webhooks procesados (prevenir replay)
            cur.execute('''
                CREATE TABLE IF NOT EXISTS processed_webhooks (
                    transaction_id TEXT PRIMARY KEY,
                    payload_hash TEXT,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            # Tabla de rate limiting tracking
            cur.execute('''
                CREATE TABLE IF NOT EXISTS rate_limit_tracking (
                    ip TEXT,
                    endpoint TEXT,
                    count INTEGER DEFAULT 1,
                    last_request TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (ip, endpoint)
                )
            ''')
            
            # Insertar productos iniciales si no existen
            productos_iniciales = [
                ("manilla_cuarzo_rosa", "Manilla Cuarzo Rosa", 25000, 100),
                ("manilla_ojito", "Manilla Ojo Turco", 20000, 100),
                ("pulsera_macrame", "Pulsera Macramé", 30000, 100),
                ("collar_cuarzo", "Collar Cuarzo", 45000, 100),
                ("collar_esmeralda", "Collar Esmeralda", 85000, 50),
                ("mochila_crochet", "Mochila Crochet", 120000, 30),
                ("mochila_wayuu", "Mochila Wayuu", 150000, 30),
                ("balsamo_labial", "Bálsamo Labial Orgánico", 15000, 200),
                ("crema_natural", "Crema Hidratante Natural", 35000, 100),
            ]
            
            for sku, nombre, precio, stock in productos_iniciales:
                cur.execute('''
                    INSERT INTO productos (sku, nombre, precio, stock)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (sku) DO UPDATE SET
                        nombre = EXCLUDED.nombre,
                        precio = EXCLUDED.precio,
                        updated_at = CURRENT_TIMESTAMP
                ''', (sku, nombre, precio, stock))
            
            # Índices
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_reference ON orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_orders_transaction ON orders(transaction_id)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_reference ON pending_orders(reference)')
            cur.execute('CREATE INDEX IF NOT EXISTS idx_pending_expires ON pending_orders(expires_at)')
            
            logger.info("Base de datos inicializada correctamente")

# Inicializar DB
init_database()

# ============================================================
# FUNCIONES DE BASE DE DATOS
# ============================================================

@cache.cached(timeout=300, key_prefix='catalogo')
def get_catalogo_from_db():
    """Obtiene catálogo desde PostgreSQL con cache Redis"""
    with db_pool.get_connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT sku, nombre, precio, stock FROM productos')
            rows = cur.fetchall()
            return {row['sku']: {"nombre": row['nombre'], "precio": row['precio'], "stock": row['stock']} for row in rows}

def actualizar_stock_con_lock(sku: str, cantidad: int) -> bool:
    """Actualiza stock con FOR UPDATE (lock de fila) para prevenir race conditions"""
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            # Lock de fila
            cur.execute('SELECT stock FROM productos WHERE sku = %s FOR UPDATE', (sku,))
            row = cur.fetchone()
            if not row:
                return False
            stock_actual = row[0]
            if stock_actual < cantidad:
                return False
            cur.execute('UPDATE productos SET stock = stock - %s, updated_at = CURRENT_TIMESTAMP WHERE sku = %s', (cantidad, sku))
            # Invalidar cache
            cache.delete('catalogo')
            return True

def guardar_orden_pendiente(reference: str, total: int, products: List[Dict], ip_client: str) -> bool:
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            expires_at = datetime.now() + timedelta(hours=24)
            cur.execute('''
                INSERT INTO pending_orders (reference, total, products, ip_client, expires_at)
                VALUES (%s, %s, %s, %s, %s)
            ''', (reference, total, json.dumps(products), ip_client, expires_at))
            logger.info("Orden pendiente guardada", extra={"reference": reference, "total": total})
            return True

def obtener_orden_pendiente(reference: str) -> Optional[Dict]:
    with db_pool.get_connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT * FROM pending_orders WHERE reference = %s AND expires_at > NOW()', (reference,))
            row = cur.fetchone()
            if row:
                return {"reference": row["reference"], "total": row["total"], "products": json.loads(row["products"]), "ip_client": row["ip_client"]}
            return None

def eliminar_orden_pendiente(reference: str) -> bool:
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute('DELETE FROM pending_orders WHERE reference = %s', (reference,))
            return True

def guardar_orden_definitiva(reference: str, status: str, total: int, products: List[Dict], 
                              transaction_id: str = None, payment_method: str = None,
                              ip_client: str = None) -> bool:
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute('''
                INSERT INTO orders (reference, status, total, products, transaction_id, payment_method, ip_client)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            ''', (reference, status, total, json.dumps(products), transaction_id, payment_method, ip_client))
            logger.info("Orden definitiva guardada", extra={"reference": reference, "status": status})
            return True

def orden_ya_pagada(reference: str) -> bool:
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM orders WHERE reference = %s AND status = %s', (reference, 'paid'))
            return cur.fetchone() is not None

def webhook_ya_procesado(transaction_id: str, payload_hash: str = None) -> bool:
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            if payload_hash:
                cur.execute('SELECT 1 FROM processed_webhooks WHERE transaction_id = %s OR payload_hash = %s', (transaction_id, payload_hash))
            else:
                cur.execute('SELECT 1 FROM processed_webhooks WHERE transaction_id = %s', (transaction_id,))
            return cur.fetchone() is not None

def marcar_webhook_procesado(transaction_id: str, payload_hash: str = None):
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO processed_webhooks (transaction_id, payload_hash) VALUES (%s, %s)', (transaction_id, payload_hash))

# ============================================================
# CONSTANTES
# ============================================================
PASSWORD_SALT = os.getenv("PASSWORD_SALT")
UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD")
if UPLOAD_PASSWORD:
    PASSWORD_HASH = hashlib.pbkdf2_hmac('sha256', UPLOAD_PASSWORD.encode(), PASSWORD_SALT.encode(), 100000).hex()
else:
    PASSWORD_HASH = None

WOMPI_PUBLIC_KEY = os.getenv("WOMPI_PUBLIC_KEY")
WOMPI_PRIVATE_KEY = os.getenv("WOMPI_PRIVATE_KEY")
WOMPI_EVENTS_KEY = os.getenv("WOMPI_EVENTS_KEY")
WOMPI_WEBHOOK_SECRET = os.getenv("WOMPI_WEBHOOK_SECRET")

WOMPI_API_URL = "https://api.wompi.co/v1"
WOMPI_BASE_URL = WOMPI_API_URL if IS_PRODUCTION else "https://api-sandbox.wompi.co/v1"

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")
HF_TOKEN = os.getenv("HF_TOKEN")
MODEL = os.getenv("MODEL", "meta-llama/Llama-3.1-8B-Instruct")

ALLOWED_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp', 'gif'}
MAX_PRODUCT_QUANTITY = 10
MAX_TOTAL_ITEMS = 50

# ============================================================
# VALIDACIÓN DE CARRITO
# ============================================================

def validar_carrito(productos: List[Dict]) -> tuple:
    """Valida carrito contra base de datos"""
    catalogo = get_catalogo_from_db()
    total = 0
    productos_validados = []
    items_totales = 0
    seen_skus = defaultdict(int)
    
    for item in productos:
        sku = item.get('sku', '')
        cantidad = item.get('cantidad', 1)
        
        try:
            cantidad = int(cantidad)
        except (TypeError, ValueError):
            return 0, [], {"error": "Cantidad inválida"}
        
        if cantidad <= 0:
            return 0, [], {"error": f"Cantidad inválida para {sku}"}
        
        if cantidad > MAX_PRODUCT_QUANTITY:
            return 0, [], {"error": f"Máximo {MAX_PRODUCT_QUANTITY} unidades por producto"}
        
        items_totales += cantidad
        if items_totales > MAX_TOTAL_ITEMS:
            return 0, [], {"error": f"Máximo {MAX_TOTAL_ITEMS} productos por orden"}
        
        if sku not in catalogo:
            return 0, [], {"error": f"Producto no encontrado: {sku}"}
        
        producto = catalogo[sku]
        if producto["stock"] < cantidad:
            return 0, [], {"error": f"Stock insuficiente para {producto['nombre']}. Disponible: {producto['stock']}"}
        
        seen_skus[sku] += cantidad
    
    for sku, cantidad in seen_skus.items():
        producto = catalogo[sku]
        precio = producto['precio']
        subtotal = precio * cantidad
        total += subtotal
        productos_validados.append({
            'sku': sku,
            'nombre': producto['nombre'],
            'precio': precio,
            'cantidad': cantidad,
            'subtotal': subtotal
        })
    
    return total, productos_validados, None

# ============================================================
# VERIFICACIÓN DE WOMPI (IP + FIRMA + TIMESTAMP)
# ============================================================

def verificar_firma_wompi(payload: bytes, signature_header: str, timestamp_header: str) -> bool:
    try:
        if not signature_header or not timestamp_header:
            return False
        
        try:
            request_time = int(timestamp_header)
            current_time = int(time.time())
            if abs(current_time - request_time) > 300:
                logger.warning("Timestamp inválido", extra={"time_diff": abs(current_time - request_time)})
                return False
        except ValueError:
            return False
        
        secret = WOMPI_WEBHOOK_SECRET
        concatenated = f"{timestamp_header}.{payload.decode('utf-8')}"
        expected = hmac.new(secret.encode(), concatenated.encode(), hashlib.sha256).hexdigest()
        
        if hmac.compare_digest(expected, signature_header):
            return True
        
        try:
            signature_decoded = base64.b64decode(signature_header).hex()
            if hmac.compare_digest(expected, signature_decoded):
                return True
        except:
            pass
        
        return False
        
    except Exception as e:
        logger.error("Error verificando firma", extra={"error": str(e)})
        return False

# ============================================================
# DECORADORES
# ============================================================

def require_upload_auth(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not PASSWORD_HASH:
            return jsonify({"success": False, "error": "Sistema no configurado"}), 500
        
        password = request.form.get("password") or request.headers.get("X-Upload-Password")
        if not password:
            return jsonify({"success": False, "error": "Se requiere contraseña"}), 401
        
        input_hash = hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex()
        if not hmac.compare_digest(input_hash, PASSWORD_HASH):
            logger.warning("Contraseña incorrecta", extra={"ip": request.remote_addr})
            return jsonify({"success": False, "error": "Contraseña incorrecta"}), 401
        return f(*args, **kwargs)
    return decorated_function

def require_wompi_webhook_auth(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if request.content_type != "application/json":
            return jsonify({"error": "Invalid content type"}), 400
        
        signature = request.headers.get("X-Signature") or request.headers.get("X-Event-Signature")
        timestamp = request.headers.get("X-Timestamp")
        
        if not signature or not timestamp:
            return jsonify({"error": "Signature and timestamp required"}), 401
        
        payload = request.get_data()
        
        if not verificar_firma_wompi(payload, signature, timestamp):
            logger.warning("Firma inválida en webhook", extra={"ip": request.remote_addr})
            return jsonify({"error": "Invalid signature"}), 401
        
        return f(*args, **kwargs)
    return decorated_function

def sanitize_html(text: str, max_length: int = 500) -> str:
    if not text:
        return ""
    text = text[:max_length]
    allowed_tags = ['strong', 'em', 'br', 'p']
    return bleach.clean(text, tags=allowed_tags, attributes={}, strip=True)

def validar_tipo_archivo(file) -> bool:
    try:
        try:
            import magic
            mime = magic.from_buffer(file.read(1024), mime=True)
            file.seek(0)
            return mime in ['image/jpeg', 'image/png', 'image/webp', 'image/gif']
        except ImportError:
            from PIL import Image
            img = Image.open(file)
            file.seek(0)
            return img.format.lower() in ['jpeg', 'png', 'webp', 'gif']
    except:
        file.seek(0)
        return False

def validate_file_size(file, max_size_mb: int = 10) -> bool:
    file.seek(0, os.SEEK_END)
    file_size = file.tell()
    file.seek(0)
    return file_size <= max_size_mb * 1024 * 1024

def validar_dimensiones_imagen(file, max_width=5000, max_height=5000) -> bool:
    try:
        from PIL import Image
        img = Image.open(file)
        file.seek(0)
        return img.width <= max_width and img.height <= max_height
    except:
        return True

def anonimizar_ip(ip: str) -> str:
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

def enviar_notificacion_whatsapp(reference: str, total: int, productos: List[Dict]) -> Optional[str]:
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
        
        # Enviar asíncronamente
        executor.submit(requests.get, whatsapp_url, timeout=10)
        
        logger.info("Notificación WhatsApp enviada", extra={"reference": reference})
        return whatsapp_url
    except Exception as e:
        logger.error("Error generando notificación", extra={"reference": reference, "error": str(e)})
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
        logger.error("Error sirviendo logo", extra={"error": str(e)})
        abort(404)

@app.route("/api/health")
def health():
    # Verificar conexión a DB
    try:
        get_catalogo_from_db()
        db_status = "ok"
    except Exception as e:
        db_status = f"error: {e}"
    
    return jsonify({
        "status": "ok", 
        "timestamp": time.time(),
        "database": db_status,
        "environment": ENV
    })

@app.route("/api/chat", methods=["POST"])
@limiter.limit("10 per minute")
def chat():
    try:
        data = request.get_json(force=True)
        message = sanitize_html(data.get("message", "").strip(), 500)
        
        if not message:
            return jsonify({"success": False, "response": "Por favor, escribe un mensaje válido."}), 400
        
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": message}]
        
        response = requests_session.post(
            "https://router.huggingface.co/v1/chat/completions",
            headers={"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"},
            json={"model": MODEL, "messages": messages, "max_tokens": 600, "temperature": 0.7},
            timeout=15
        )
        
        if response.status_code == 200:
            result = response.json()
            reply = sanitize_html(result["choices"][0]["message"]["content"].strip(), 1000)
            return jsonify({"success": True, "response": reply})
        
        return jsonify({"success": False, "response": "No pude responder. Contacta a Nicolle por WhatsApp."})
        
    except requests.exceptions.Timeout:
        logger.error("Timeout en chat")
        return jsonify({"success": False, "response": "El servicio tardó demasiado. Intenta de nuevo."}), 504
    except Exception as e:
        logger.error("Error en chat", extra={"error": str(e)})
        return jsonify({"success": False, "response": "Error temporal."}), 500

@app.route("/api/upload/<servicio>", methods=["POST"])
@require_upload_auth
@limiter.limit("20 per hour")
def upload_image(servicio):
    SERVICIOS_VALIDOS = ["manillas-pulseras", "collares-joyas", "mochilas-tejidas", "cuellos-bufandas", 
                         "productos-organicos", "talleres-creativos", "piedras-cristales", "disenos-personalizados"]
    
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400
    
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No se recibió archivo"}), 400
    
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Archivo sin nombre"}), 400
    
    # Validar extensión
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"success": False, "error": "Extensión no permitida"}), 400
    
    # Validar MIME real
    if not validar_tipo_archivo(file):
        return jsonify({"success": False, "error": "Tipo de archivo no permitido"}), 400
    
    # Validar tamaño
    if not validate_file_size(file, 10):
        return jsonify({"success": False, "error": "El archivo no puede superar los 10MB"}), 400
    
    # Validar dimensiones
    if not validar_dimensiones_imagen(file):
        return jsonify({"success": False, "error": "La imagen es demasiado grande (máx 5000x5000)"}), 400
    
    # Generar nombre seguro
    safe_filename = f"{uuid.uuid4().hex}.{ext}"
    
    result = cloudinary.uploader.upload(
        file,
        folder=f"nicolle/{servicio}",
        public_id=safe_filename.rsplit(".", 1)[0],
        transformation=[{"width": 800, "height": 800, "crop": "limit", "quality": "auto:good"}]
    )
    
    logger.info("Imagen subida", extra={"public_id": result['public_id'], "servicio": servicio})
    return jsonify({"success": True, "url": result["secure_url"], "public_id": result["public_id"]})

@app.route("/api/create-payment", methods=["POST"])
@limiter.limit("10 per hour")
def create_payment():
    try:
        data = request.get_json(force=True)
        carrito = data.get("carrito", [])
        
        if not carrito or not isinstance(carrito, list):
            return jsonify({"success": False, "error": "Carrito inválido"}), 400
        
        # Validar carrito completo
        total_real, productos_validados, error = validar_carrito(carrito)
        
        if error:
            return jsonify({"success": False, "error": error}), 400
        
        if total_real <= 0:
            return jsonify({"success": False, "error": "Carrito vacío o inválido"}), 400
        
        referencia = f"NICOLLE-{uuid.uuid4().hex[:10].upper()}"
        
        # Guardar orden pendiente
        if not guardar_orden_pendiente(referencia, total_real, productos_validados, anonimizar_ip(request.remote_addr)):
            return jsonify({"success": False, "error": "Error interno"}), 500
        
        # NO enviar amount en URL - solo referencia
        payment_url = f"https://checkout.wompi.co/l/mRnWxa?reference={referencia}&return_url={SITE_URL}/payment-result"
        
        logger.info("Pago creado", extra={"reference": referencia, "total": total_real})
        return jsonify({"success": True, "payment_url": payment_url, "reference": referencia})
        
    except Exception as e:
        logger.error("Error creando pago", extra={"error": str(e)})
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/wompi-webhook", methods=["POST"])
@require_wompi_webhook_auth
def wompi_webhook():
    try:
        data = request.get_json(force=True)
        
        event_type = data.get("event")
        transaction_data = data.get("data", {}).get("transaction", {})
        
        transaction_id = transaction_data.get("id")
        reference = transaction_data.get("reference")
        status = transaction_data.get("status")
        amount = transaction_data.get("amount_in_cents", 0) / 100
        currency = transaction_data.get("currency", "COP")
        
        # Validar referencia
        if not reference or not reference.startswith("NICOLLE-"):
            logger.warning("Referencia inválida en webhook", extra={"reference": reference})
            return jsonify({"error": "Invalid reference"}), 400
        
        # Validar moneda
        if currency != "COP":
            logger.warning("Moneda inválida en webhook", extra={"currency": currency})
            return jsonify({"error": "Invalid currency"}), 400
        
        # Calcular hash del payload para idempotencia
        payload_hash = hashlib.sha256(request.get_data()).hexdigest()
        
        # Prevenir replay attack
        if webhook_ya_procesado(transaction_id, payload_hash):
            logger.info("Webhook duplicado ignorado", extra={"transaction_id": transaction_id})
            return jsonify({"success": True, "message": "Already processed"}), 200
        
        if event_type in ["transaction.created", "transaction.updated"] and status == "APPROVED":
            orden_pendiente = obtener_orden_pendiente(reference)
            
            if not orden_pendiente:
                logger.warning("Orden pendiente no encontrada", extra={"reference": reference})
                return jsonify({"success": False, "error": "Order not found"}), 404
            
            # Validar monto
            if abs(amount - orden_pendiente["total"]) > 0.01:
                logger.error("MONTO NO COINCIDE", extra={"webhook_amount": amount, "order_amount": orden_pendiente["total"]})
                return jsonify({"error": "Amount mismatch"}), 400
            
            # Verificar que no esté ya pagada
            if orden_ya_pagada(reference):
                logger.info("Orden ya estaba pagada", extra={"reference": reference})
                marcar_webhook_procesado(transaction_id, payload_hash)
                return jsonify({"success": True, "message": "Already paid"}), 200
            
            # Actualizar stock con transacción
            for producto in orden_pendiente["products"]:
                if not actualizar_stock_con_lock(producto["sku"], producto["cantidad"]):
                    logger.error("Error actualizando stock", extra={"sku": producto["sku"]})
                    return jsonify({"error": "Stock update failed"}), 500
            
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
            marcar_webhook_procesado(transaction_id, payload_hash)
            
            # Enviar notificación asíncrona
            executor.submit(enviar_notificacion_whatsapp, reference, orden_pendiente["total"], orden_pendiente["products"])
            
            logger.info("Pago confirmado", extra={"reference": reference, "transaction_id": transaction_id})
            return jsonify({"success": True, "message": "Order processed"}), 200
        
        elif status in ["DECLINED", "VOIDED", "ERROR"]:
            logger.info("Pago fallido", extra={"reference": reference, "status": status})
            marcar_webhook_procesado(transaction_id, payload_hash)
        
        return jsonify({"success": True}), 200
        
    except Exception as e:
        logger.error("Error en webhook", extra={"error": str(e)})
        return jsonify({"success": False, "error": "Internal error"}), 500

@app.route("/api/payment-status", methods=["GET"])
@limiter.limit("30 per minute")
def payment_status():
    reference = request.args.get("reference", "")
    
    if not reference:
        return jsonify({"status": "unknown"}), 400
    
    if orden_ya_pagada(reference):
        return jsonify({"status": "confirmed"})
    
    orden_pendiente = obtener_orden_pendiente(reference)
    if orden_pendiente:
        return jsonify({"status": "pending"})
    
    return jsonify({"status": "not_found"})

@app.route("/api/catalogo", methods=["GET"])
@limiter.limit("100 per minute")
@cache.cached(timeout=60)
def get_catalogo_endpoint():
    """Endpoint público para obtener catálogo"""
    catalogo = get_catalogo_from_db()
    public_catalogo = {sku: {"nombre": p["nombre"], "stock": p["stock"]} for sku, p in catalogo.items()}
    return jsonify({"success": True, "catalogo": public_catalogo})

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
            
            function checkPaymentStatus() {
                let attempts = 0;
                const maxAttempts = 30;
                
                function check() {
                    attempts++;
                    fetch('/api/payment-status?reference=' + encodeURIComponent(reference))
                        .then(r => r.json())
                        .then(data => {
                            if (data.status === 'confirmed') {
                                document.getElementById('status-text').innerHTML = '✅ ¡Tu pago ha sido confirmado!';
                                document.getElementById('loader').style.display = 'none';
                                document.getElementById('whatsapp-note').style.display = 'block';
                                setTimeout(function() { window.location.href = '/'; }, 5000);
                            } else if (data.status === 'not_found' && attempts >= maxAttempts) {
                                document.getElementById('status-text').innerHTML = '⏳ Tu pago está siendo procesado. Recibirás una confirmación por WhatsApp.';
                                document.getElementById('loader').style.display = 'none';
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
                if (reference) {
                    check();
                } else {
                    document.getElementById('loader').style.display = 'none';
                    document.getElementById('status-text').innerHTML = '✅ ¡Gracias por tu compra! Nicolle te contactará por WhatsApp.';
                    document.getElementById('whatsapp-note').style.display = 'block';
                }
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

@app.errorhandler(404)
def not_found(error):
    return jsonify({"error": "Recurso no encontrado"}), 404

@app.errorhandler(429)
def rate_limit_handler(error):
    return jsonify({"success": False, "error": "Demasiadas solicitudes. Por favor, espera un momento."}), 429

@app.errorhandler(500)
def internal_error(error):
    logger.error("Error interno", extra={"error": str(error)})
    return jsonify({"success": False, "error": "Error interno del servidor"}), 500

# ============================================================
# INICIO
# ============================================================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    
    logger.info("Iniciando servidor", extra={"port": port, "mode": ENV})
    
    app.run(
        host="0.0.0.0",
        port=port,
        debug=False,
        use_reloader=False
    )
