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

# Cargar variables de entorno
load_dotenv()

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')
app.secret_key = os.getenv("SECRET_KEY")  # SIN FALLBACK - solo desde entorno
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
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
    "WHATSAPP_NUMBER"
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
WOMPI_PUBLIC_KEY = os.getenv("WOMPI_PUBLIC_KEY")
WOMPI_WEBHOOK_SECRET = os.getenv("WOMPI_WEBHOOK_SECRET")

# WhatsApp
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER")
SITE_URL = os.getenv("SITE_URL", "https://nicolle-saenz.onrender.com")

# Archivo de órdenes
ORDENES_FILE = os.getenv("ORDENES_FILE", "ordenes.json")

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
# FUNCIONES AUXILIARES
# ============================================================

def sanitize_input(text: str, max_length: int = 500) -> str:
    if not text:
        return ""
    text = text[:max_length]
    text = re.sub(r'[<>]', '', text)
    return text.strip()

def guardar_orden(orden):
    try:
        if os.path.exists(ORDENES_FILE):
            with open(ORDENES_FILE, 'r') as f:
                ordenes = json.load(f)
        else:
            ordenes = []
        
        ordenes.append(orden)
        
        with open(ORDENES_FILE, 'w') as f:
            json.dump(ordenes, f, indent=2, default=str)
        return True
    except Exception as e:
        print(f"Error guardando orden: {e}")
        return False

def enviar_notificacion_whatsapp(orden):
    try:
        productos_texto = ""
        for producto in orden['productos']:
            precio_formateado = f"{producto['precio']:,.0f}".replace(",", ".")
            productos_texto += f"• {producto['nombre']} x{producto['cantidad']} - ${precio_formateado} COP\n"
        
        total_formateado = f"{orden['total']:,.0f}".replace(",", ".")
        
        fecha_obj = datetime.fromisoformat(orden['fecha'])
        fecha_formateada = fecha_obj.strftime("%d/%m/%Y %H:%M:%S")
        
        mensaje = f"""✨ *NUEVA COMPRA EN TIENDA NICOLLE* ✨

📅 *Fecha:* {fecha_formateada}
💰 *Total:* ${total_formateado} COP

📦 *Productos comprados:*
{productos_texto}

🆔 *Referencia:* {orden['referencia']}

💛 *Tejidos con alma, hechos a mano*"""
        
        mensaje_codificado = urllib.parse.quote(mensaje)
        whatsapp_url = f"https://wa.me/{WHATSAPP_NUMBER}?text={mensaje_codificado}"
        
        print(f"🔔 NOTIFICACIÓN GENERADA para orden {orden['referencia']}")
        return whatsapp_url
    except Exception as e:
        print(f"Error generando notificación: {e}")
        return None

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
    if not password or hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex() != PASSWORD_HASH:
        return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado."}), 401

    if "file" not in request.files:
        return jsonify({"success": False, "error": "No se recibió archivo"}), 400

    file = request.files["file"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Archivo sin nombre"}), 400

    allowed = {"jpg", "jpeg", "png", "webp", "gif"}
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in allowed:
        return jsonify({"success": False, "error": "Solo se permiten imágenes (jpg, png, webp, gif)"}), 400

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
        
        if not password or hashlib.pbkdf2_hmac('sha256', password.encode(), PASSWORD_SALT.encode(), 100000).hex() != PASSWORD_HASH:
            return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado."}), 401
        
        if not public_id.startswith("nicolle/"):
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error eliminar imagen: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 WOMPI - PAGOS 🟢
# ============================================================

@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    try:
        data = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])
        
        if not isinstance(amount, (int, float)) or amount <= 0:
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        if carrito:
            session['pending_order'] = {
                'carrito': carrito,
                'total': amount,
                'fecha': datetime.now().isoformat(),
                'referencia': f"NICOLLE-{int(time.time())}"
            }
        
        payment_url = f"{WOMPI_PAYMENT_LINK}?amount={int(amount)}&return_url={SITE_URL}/payment-result"
        
        return jsonify({
            "success": True,
            "payment_url": payment_url,
            "reference": f"NICOLLE-{int(time.time())}"
        })
        
    except Exception as e:
        print(f"Error crear pago: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/confirmar-pago", methods=["POST"])
def confirmar_pago():
    try:
        pending_order = session.pop('pending_order', None)
        
        if pending_order:
            if os.path.exists(ORDENES_FILE):
                with open(ORDENES_FILE, 'r') as f:
                    ordenes_existentes = json.load(f)
                nuevo_id = len(ordenes_existentes) + 1
            else:
                nuevo_id = 1
            
            orden = {
                "id": nuevo_id,
                "referencia": pending_order['referencia'],
                "fecha": pending_order['fecha'],
                "total": pending_order['total'],
                "productos": pending_order['carrito'],
                "estado": "pagado"
            }
            guardar_orden(orden)
            
            whatsapp_link = enviar_notificacion_whatsapp(orden)
            
            print(f"✅ Orden #{nuevo_id} guardada y notificada")
            
            return jsonify({
                "success": True, 
                "message": "Orden guardada y notificada",
                "whatsapp_link": whatsapp_link
            })
        else:
            return jsonify({"success": False, "message": "No hay orden pendiente"})
            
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
        </style>
        <script>
            fetch('/api/confirmar-pago', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({})
            }).catch(e => console.log('Error:', e));
            try { localStorage.removeItem('carrito_nicolle'); } catch(e) {}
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
    app.run(host="0.0.0.0", port=port, debug=False)
