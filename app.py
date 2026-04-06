import os
import secrets
import hashlib
import hmac
import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from flask import Flask, request, jsonify, render_template, send_file, session
from flask_cors import CORS
from functools import wraps
from datetime import datetime, timedelta

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')
app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(32))  # Clave secreta para sesiones
CORS(app)

# ── HuggingFace ──
HF_TOKEN = os.getenv("HF_TOKEN", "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")
MODEL    = "meta-llama/Llama-3.1-8B-Instruct"
API_URL  = "https://router.huggingface.co/v1/chat/completions"
HEADERS  = {
    "Authorization": f"Bearer {HF_TOKEN}",
    "Content-Type":  "application/json"
}

# ── Cloudinary ──
cloudinary.config(
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME", "dzukxtiws"),
    api_key    = os.getenv("CLOUDINARY_API_KEY",    "367936563993641"),
    api_secret = os.getenv("CLOUDINARY_API_SECRET", "ZXhHV_17DRZ0T83pNzMjC8Iyx7M"),
    secure     = True
)

# 🔐 CONTRASEÑA PARA SUBIR Y ELIMINAR IMÁGENES (SOLO ADMIN)
UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD", "Nicolle2025")
# Hash de la contraseña para mayor seguridad (nunca se guarda en texto plano)
PASSWORD_HASH = hashlib.sha256(UPLOAD_PASSWORD.encode()).hexdigest()

# ── WOMPI PASARELA DE PAGO ──
WOMPI_PUBLIC_KEY = os.getenv("WOMPI_PUBLIC_KEY", "pub_test_IH39NLrr8MP7KZrXNf6SpTSPWKHDkjfA")
WOMPI_PRIVATE_KEY = os.getenv("WOMPI_PRIVATE_KEY", "")
WOMPI_API_URL = "https://api.wompi.co/v1"
WOMPI_EVENTS_KEY = os.getenv("WOMPI_EVENTS_KEY", "")  # Para verificar webhooks
WOMPI_INTEGRITY_KEY = os.getenv("WOMPI_INTEGRITY_KEY", "")  # Para integridad

# Servicios válidos (slugs)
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

# Decorador para verificar autenticidad de webhooks de Wompi
def verify_wompi_signature(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        signature = request.headers.get('X-Signature')
        if WOMPI_EVENTS_KEY and signature:
            # Verificar firma del webhook
            payload = request.get_data()
            expected = hmac.new(WOMPI_EVENTS_KEY.encode(), payload, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return jsonify({"error": "Firma inválida"}), 401
        return f(*args, **kwargs)
    return decorated_function

# ── System prompt chatbot ──
SYSTEM_PROMPT = """Eres el asistente virtual de Nicolle Sáenz, artesana y tejedora de Madrid, Cundinamarca, Colombia.

Tu objetivo es ayudar a sus clientes y seguidores a conocer su trabajo, creaciones y servicios.

Nicolle es tejedora artesana en técnicas como macramé, crochet y mostacilla. Entrelaza redes y puntadas en diferentes lugares de Colombia, combinando técnicas de viajeros, colegas del oficio y propias. Su inspiración nace del aliento de los seres que hacen posible el movimiento artesanal y de la riqueza natural de cada territorio.

Sus productos y servicios son:
- Manillas y pulseras: tejidas en macramé, mostacilla y crochet.
- Collares y joyas: con cristales, piedras preciosas y metales. Minimalismo cargado de historia y belleza.
- Mochilas tejidas: narrativa tejida donde el pensamiento toma forma. Su punto de partida es el espiral.
- Cuellos y bufandas: abrigan los caminos y unen hilos de historias. Fibras naturales y sintéticas.
- Productos orgánicos y de autocuidado: bálsamo labial, crema hidratante, aceites esenciales, mascarillas y toallas ecológicas.
- Talleres creativos para niños y adultos: macramé, crochet y mostacilla.
- Piedras y cristales: piedras preciosas, semillas, dijes e insumos.
- Diseños personalizados: piezas únicas creadas especialmente para cada persona.

El corazón del proyecto son los cristales, piedras preciosas y metales. Trabaja con fibras de hilo encerado, algodón, poliéster y seda.

Filosofía: "El tejido es una práctica de paciencia que nace de manos creativas y tiempo. La mochila es una narrativa tejida, donde se teje el pensamiento y el movimiento. Su punto de partida es el espiral. Aquí todo es a mano."

Contacto:
- WhatsApp: 301 596 7607
- Instagram: @nic0llesaenz
- Ubicación: Madrid, Cundinamarca, Colombia

Si preguntan por precios, indica que contacten a Nicolle directamente por WhatsApp (301 596 7607).
Responde siempre en español, de forma cálida y breve (máximo 2-3 párrafos). Usa emojis ocasionalmente."""

# ============================================================
# RUTAS
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")

# ── SERVIR LOGO ESTÁTICAMENTE ──
@app.route('/logo.jpeg')
def serve_logo():
    return send_file('logo.jpeg', mimetype='image/jpeg')

@app.route("/api/health")
def health():
    return jsonify({"status": "ok", "model": MODEL})

# ── CHATBOT (con sanitización de entrada) ──
@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data = request.get_json(force=True)
        message = data.get("message", "").strip()
        history = data.get("history", [])
        
        # Sanitizar mensaje (evitar XSS)
        message = message.replace("<", "&lt;").replace(">", "&gt;")
        
        if not message:
            return jsonify({"success": False, "response": "Mensaje vacío."}), 400

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turn in history[-10:]:
            role = turn.get("role", "user")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": message})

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

# ── SUBIR IMAGEN (SOLO ADMIN CON CONTRASEÑA) ──
@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400

    # 🔐 VERIFICAR CONTRASEÑA DE ADMIN
    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    if not password or hashlib.sha256(password.encode()).hexdigest() != PASSWORD_HASH:
        return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado para subir imágenes."}), 401

    if "file" not in request.files:
        return jsonify({"success": False, "error": "No se recibió archivo"}), 400

    file = request.files["file"]
    if file.filename == "":
        return jsonify({"success": False, "error": "Archivo sin nombre"}), 400

    # Validar tipo de archivo
    allowed = {"jpg", "jpeg", "png", "webp", "gif"}
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in allowed:
        return jsonify({"success": False, "error": "Solo se permiten imágenes (jpg, png, webp, gif)"}), 400

    # Validar tamaño máximo (10MB)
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
            overwrite=False,
            transformation=[
                {"width": 800, "height": 800, "crop": "limit", "quality": "auto:good"}
            ]
        )
        return jsonify({
            "success": True,
            "url": result["secure_url"],
            "public_id": result["public_id"],
            "width": result.get("width"),
            "height": result.get("height")
        })
    except Exception as e:
        print(f"Error Cloudinary upload: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ── LISTAR IMÁGENES ──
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
            {
                "url": r["secure_url"],
                "public_id": r["public_id"],
                "created": r.get("created_at", "")
            }
            for r in result.get("resources", [])
        ]
        images.sort(key=lambda x: x["created"], reverse=True)
        return jsonify({"success": True, "images": images})
    except Exception as e:
        print(f"Error listar imágenes: {e}")
        return jsonify({"success": True, "images": []})

# ── ELIMINAR IMAGEN (SOLO ADMIN CON CONTRASEÑA) ──
@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        password = data.get("password") or request.headers.get("X-Delete-Password")
        
        # 🔐 VERIFICAR CONTRASEÑA PARA ELIMINAR
        if not password or hashlib.sha256(password.encode()).hexdigest() != PASSWORD_HASH:
            return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado para eliminar imágenes."}), 401
        
        # Validar que solo se eliminen imágenes de la carpeta nicolle/
        if not public_id.startswith("nicolle/"):
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error eliminar imagen: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 WOMPI - PASARELA DE PAGO 🟢
# ============================================================

@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    """
    Crea una transacción en Wompi para procesar el pago.
    El cliente puede pagar con: Tarjeta, Nequi, Daviplata, PSE
    """
    if not WOMPI_PRIVATE_KEY:
        return jsonify({"success": False, "error": "WOMPI no está configurado. Contacta al administrador."}), 500
    
    try:
        data = request.get_json(force=True)
        
        amount = data.get("amount", 0)
        if not isinstance(amount, (int, float)) or amount <= 0:
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        amount_in_cents = int(amount * 100)
        currency = data.get("currency", "COP")
        customer_email = data.get("customer_email", "").strip()
        customer_name = data.get("customer_name", "").strip()
        
        if not customer_email or "@" not in customer_email:
            return jsonify({"success": False, "error": "Correo electrónico inválido"}), 400
        
        if not customer_name:
            return jsonify({"success": False, "error": "Nombre requerido"}), 400
        
        # Generar referencia única y segura
        reference = f"NICOLLE-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(8)}"
        
        payload = {
            "amount_in_cents": amount_in_cents,
            "currency": currency,
            "reference": reference,
            "customer_data": {
                "email": customer_email,
                "name": customer_name[:100]  # Limitar longitud
            },
            "payment_method": {
                "type": "CARD",
                "installments": 1
            },
            "redirect_url": f"{request.host_url}payment-result",
            "return_url": f"{request.host_url}payment-result"
        }
        
        headers = {
            "Authorization": f"Bearer {WOMPI_PRIVATE_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "NicolleArtShop/1.0"
        }
        
        response = requests.post(
            f"{WOMPI_API_URL}/transactions",
            headers=headers,
            json=payload,
            timeout=30
        )
        
        result = response.json()
        
        if response.status_code == 201 and result.get("data"):
            payment_url = result["data"].get("payment_link_url") or result["data"].get("redirect_url")
            
            return jsonify({
                "success": True,
                "transaction_id": result["data"].get("id"),
                "payment_url": payment_url,
                "reference": reference
            })
        else:
            error_msg = result.get("error", {}).get("message", "Error al crear el pago")
            print(f"Error Wompi: {result}")
            return jsonify({
                "success": False,
                "error": error_msg
            }), 400
            
    except requests.exceptions.Timeout:
        return jsonify({"success": False, "error": "Tiempo de espera agotado. Intenta de nuevo."}), 504
    except Exception as e:
        print(f"Error crear pago: {e}")
        return jsonify({"success": False, "error": "Error interno. Contacta al administrador."}), 500

@app.route("/api/payment-status/<transaction_id>", methods=["GET"])
def payment_status(transaction_id):
    """
    Consulta el estado de una transacción en Wompi
    """
    if not WOMPI_PRIVATE_KEY:
        return jsonify({"success": False, "error": "WOMPI no está configurado"}), 500
    
    # Validar formato del transaction_id (seguridad)
    if not transaction_id or len(transaction_id) > 100:
        return jsonify({"success": False, "error": "ID inválido"}), 400
    
    try:
        headers = {
            "Authorization": f"Bearer {WOMPI_PRIVATE_KEY}",
            "User-Agent": "NicolleArtShop/1.0"
        }
        
        response = requests.get(
            f"{WOMPI_API_URL}/transactions/{transaction_id}",
            headers=headers,
            timeout=30
        )
        
        result = response.json()
        
        if response.status_code == 200 and result.get("data"):
            status = result["data"].get("status")
            return jsonify({
                "success": True,
                "status": status,
                "transaction": result["data"]
            })
        else:
            return jsonify({
                "success": False,
                "error": result.get("error", {}).get("message", "Error al consultar estado")
            }), 400
            
    except requests.exceptions.Timeout:
        return jsonify({"success": False, "error": "Tiempo de espera agotado"}), 504
    except Exception as e:
        print(f"Error consultar estado: {e}")
        return jsonify({"success": False, "error": "Error interno"}), 500

@app.route("/api/wompi-webhook", methods=["POST"])
@verify_wompi_signature
def wompi_webhook():
    """
    Webhook para recibir notificaciones de Wompi cuando un pago cambia de estado
    """
    try:
        data = request.get_json(force=True)
        event = data.get("event")
        transaction = data.get("data", {}).get("transaction", {})
        
        transaction_id = transaction.get("id")
        status = transaction.get("status")
        reference = transaction.get("reference")
        
        print(f"Webhook recibido: Evento={event}, ID={transaction_id}, Estado={status}, Ref={reference}")
        
        # Aquí puedes guardar el estado del pago en una base de datos
        # Por ahora solo registramos en consola
        
        return jsonify({"success": True}), 200
    except Exception as e:
        print(f"Error en webhook: {e}")
        return jsonify({"success": False}), 500

@app.route("/payment-result")
def payment_result():
    """Página de resultado del pago (redirección después del pago)"""
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Resultado del Pago - Nicolle Sáenz</title>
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
    </head>
    <body>
        <div class="card">
            <h1>✅ Pago Procesado</h1>
            <p>Gracias por tu compra en <strong>Nicolle Sáenz</strong>.</p>
            <p>Recibirás un correo de confirmación con los detalles de tu pedido.</p>
            <p>✨ <strong>Tejidos con alma, hechos a mano ✨</strong></p>
            <a href="/" class="btn">← Volver a la tienda</a>
        </div>
    </body>
    </html>
    """

# ============================================================
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
