import os
import secrets
import hashlib
import hmac
import time
import json
import urllib.parse
import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from flask import Flask, request, jsonify, render_template, send_file, session, redirect, url_for
from flask_cors import CORS
from functools import wraps
from datetime import datetime, timedelta

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')
app.secret_key = os.getenv("SECRET_KEY", secrets.token_hex(32))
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
PASSWORD_HASH = hashlib.sha256(UPLOAD_PASSWORD.encode()).hexdigest()

# ── WOMPI LINK DE PAGO DIRECTO (ACTUALIZADO) ──
WOMPI_PAYMENT_LINK = "https://checkout.wompi.co/l/mRnWxa"

# ── NÚMERO DE WHATSAPP PARA NOTIFICACIONES ──
WHATSAPP_NUMBER = "573015967607"  # Número de Nicolle

# Archivo para guardar órdenes (en producción usa una base de datos)
ORDENES_FILE = "ordenes.json"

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

def guardar_orden(orden):
    """Guarda una orden en el archivo JSON"""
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
    """Envía un mensaje de WhatsApp con los detalles de la orden"""
    try:
        # Construir mensaje con los productos
        productos_texto = ""
        for producto in orden['productos']:
            precio_formateado = f"{producto['precio']:,.0f}".replace(",", ".")
            productos_texto += f"• {producto['nombre']} x{producto['cantidad']} - ${precio_formateado} COP\n"
        
        total_formateado = f"{orden['total']:,.0f}".replace(",", ".")
        
        # Formatear fecha
        fecha_obj = datetime.fromisoformat(orden['fecha'])
        fecha_formateada = fecha_obj.strftime("%d/%m/%Y %H:%M:%S")
        
        mensaje = f"""✨ *NUEVA COMPRA EN TIENDA NICHOLLE* ✨

📅 *Fecha:* {fecha_formateada}
💰 *Total:* ${total_formateado} COP

📦 *Productos comprados:*
{productos_texto}

🆔 *Referencia:* {orden['referencia']}

💛 *Tejidos con alma, hechos a mano*"""
        
        # Codificar mensaje para URL
        mensaje_codificado = urllib.parse.quote(mensaje)
        
        # URL de WhatsApp (abre el chat con el mensaje pre-escrito)
        whatsapp_url = f"https://wa.me/{WHATSAPP_NUMBER}?text={mensaje_codificado}"
        
        print(f"🔔 NOTIFICACIÓN GENERADA para orden {orden['referencia']}")
        print(f"📱 Enlace WhatsApp: {whatsapp_url}")
        
        # También podemos enviar usando la API de WhatsApp Business si está configurada
        # Por ahora, generamos el enlace y lo registramos
        
        return whatsapp_url
    except Exception as e:
        print(f"Error generando notificación: {e}")
        return None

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
        message = data.get("message", "").strip()
        history = data.get("history", [])
        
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

@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400

    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    if not password or hashlib.sha256(password.encode()).hexdigest() != PASSWORD_HASH:
        return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado para subir imágenes."}), 401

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

@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        password = data.get("password") or request.headers.get("X-Delete-Password")
        
        if not password or hashlib.sha256(password.encode()).hexdigest() != PASSWORD_HASH:
            return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado para eliminar imágenes."}), 401
        
        if not public_id.startswith("nicolle/"):
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error eliminar imagen: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
# 🟢 WOMPI - LINK DE PAGO DIRECTO CON NOTIFICACIONES 🟢
# ============================================================

@app.route("/api/create-payment", methods=["POST"])
def create_payment():
    try:
        data = request.get_json(force=True)
        amount = data.get("amount", 0)
        carrito = data.get("carrito", [])
        
        if not isinstance(amount, (int, float)) or amount <= 0:
            return jsonify({"success": False, "error": "Monto inválido"}), 400
        
        # Guardar el carrito en sesión para recuperarlo después del pago
        if carrito:
            session['pending_order'] = {
                'carrito': carrito,
                'total': amount,
                'fecha': datetime.now().isoformat(),
                'referencia': f"NICOLLE-{int(time.time())}"
            }
        
        # URL de tu sitio
        TU_SITIO_URL = "https://nicolle-saenz.onrender.com"
        
        # Crear URL de pago con return_url (redirección automática)
        payment_url = f"{WOMPI_PAYMENT_LINK}?amount={int(amount)}&return_url={TU_SITIO_URL}/payment-result"
        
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
    """Endpoint para confirmar que el pago fue exitoso, guardar la orden y notificar a Nicolle"""
    try:
        data = request.get_json(force=True)
        referencia = data.get("referencia", "")
        
        # Recuperar la orden pendiente de la sesión
        pending_order = session.pop('pending_order', None)
        
        if pending_order:
            # Contar órdenes existentes
            if os.path.exists(ORDENES_FILE):
                with open(ORDENES_FILE, 'r') as f:
                    ordenes_existentes = json.load(f)
                nuevo_id = len(ordenes_existentes) + 1
            else:
                nuevo_id = 1
            
            # Guardar la orden permanentemente
            orden = {
                "id": nuevo_id,
                "referencia": pending_order['referencia'],
                "fecha": pending_order['fecha'],
                "total": pending_order['total'],
                "productos": pending_order['carrito'],
                "estado": "pagado"
            }
            guardar_orden(orden)
            
            # 🔔 ENVIAR NOTIFICACIÓN A NICHOLLE 🔔
            whatsapp_link = enviar_notificacion_whatsapp(orden)
            
            print(f"✅ Orden #{nuevo_id} guardada y notificada")
            print(f"📱 WhatsApp link: {whatsapp_link}")
            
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
            // Notificar al servidor que el pago fue exitoso
            fetch('/api/confirmar-pago', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({referencia: window.location.search})
            }).then(() => {
                // Limpiar el carrito en localStorage
                localStorage.removeItem('carrito_nicolle');
                console.log('Carrito limpiado y orden guardada');
            }).catch(e => console.log('Error:', e));
            
            // Redirigir a la tienda después de 3 segundos
            setTimeout(function() {
                window.location.href = '/';
            }, 3000);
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
