import os
import requests
import cloudinary
import cloudinary.uploader
import cloudinary.api
from flask import Flask, request, jsonify, render_template, send_file
from flask_cors import CORS

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__, static_folder='.', static_url_path='')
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

# 🔐 CONTRASEÑA PARA SUBIR Y ELIMINAR IMÁGENES
UPLOAD_PASSWORD = os.getenv("UPLOAD_PASSWORD", "Nicolle2025")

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

# ── CHATBOT ──
@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data       = request.get_json(force=True)
        message    = data.get("message", "").strip()
        history    = data.get("history", [])
        user_name  = data.get("user_name")

        if not message:
            return jsonify({"success": False, "response": "Mensaje vacío."}), 400

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turn in history[-10:]:
            role    = turn.get("role", "user")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": message})

        payload = {
            "model":       MODEL,
            "messages":    messages,
            "max_tokens":  600,
            "temperature": 0.7,
            "stream":      False
        }

        response = requests.post(API_URL, headers=HEADERS, json=payload, timeout=30)
        result   = response.json()

        if "choices" in result and result["choices"]:
            reply = result["choices"][0]["message"]["content"].strip()
            return jsonify({"success": True, "response": reply})
        else:
            return jsonify({
                "success":  False,
                "response": "🌿 No pude responder ahora. Contacta a Nicolle por WhatsApp: **301 596 7607**"
            })

    except requests.exceptions.Timeout:
        return jsonify({"success": False, "response": "⏳ El modelo tardó demasiado. Intenta de nuevo."}), 504
    except Exception as e:
        print(f"Error chat: {e}")
        return jsonify({"success": False, "response": "⚠️ Error. Intenta de nuevo."}), 500

# ── SUBIR IMAGEN (CON CONTRASEÑA PROTEGIDA) ──
@app.route("/api/upload/<servicio>", methods=["POST"])
def upload_image(servicio):
    if servicio not in SERVICIOS_VALIDOS:
        return jsonify({"success": False, "error": "Servicio no válido"}), 400

    # 🔐 VERIFICAR CONTRASEÑA
    password = request.form.get("password") or request.headers.get("X-Upload-Password")
    if password != UPLOAD_PASSWORD:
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

    try:
        result = cloudinary.uploader.upload(
            file,
            folder      = f"nicolle/{servicio}",
            use_filename= True,
            unique_filename=True,
            overwrite   = False,
            transformation=[
                {"width": 800, "height": 800, "crop": "limit", "quality": "auto:good"}
            ]
        )
        return jsonify({
            "success":    True,
            "url":        result["secure_url"],
            "public_id":  result["public_id"],
            "width":      result.get("width"),
            "height":     result.get("height")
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
            type        = "upload",
            prefix      = f"nicolle/{servicio}/",
            max_results = 50,
            resource_type="image"
        )
        images = [
            {
                "url":       r["secure_url"],
                "public_id": r["public_id"],
                "created":   r.get("created_at", "")
            }
            for r in result.get("resources", [])
        ]
        images.sort(key=lambda x: x["created"], reverse=True)
        return jsonify({"success": True, "images": images})
    except Exception as e:
        print(f"Error listar imágenes: {e}")
        return jsonify({"success": True, "images": []})

# ── ELIMINAR IMAGEN (CON CONTRASEÑA PROTEGIDA) ──
@app.route("/api/delete-image", methods=["POST"])
def delete_image():
    try:
        data = request.get_json(force=True)
        public_id = data.get("public_id", "")
        password = data.get("password") or request.headers.get("X-Delete-Password")
        
        # 🔐 VERIFICAR CONTRASEÑA PARA ELIMINAR
        if password != UPLOAD_PASSWORD:
            return jsonify({"success": False, "error": "Contraseña incorrecta. No autorizado para eliminar imágenes."}), 401
        
        if not public_id.startswith("nicolle/"):
            return jsonify({"success": False, "error": "No autorizado"}), 403
        
        cloudinary.uploader.destroy(public_id)
        return jsonify({"success": True})
    except Exception as e:
        print(f"Error eliminar imagen: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ============================================================
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
