import os
import requests
from flask import Flask, request, jsonify, render_template
from flask_cors import CORS

# ============================================================
# CONFIGURACIÓN
# ============================================================
app = Flask(__name__)
CORS(app)

HF_TOKEN = os.getenv("HF_TOKEN", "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")
MODEL    = "meta-llama/Llama-3.1-8B-Instruct"
API_URL  = "https://router.huggingface.co/v1/chat/completions"

HEADERS  = {
    "Authorization": f"Bearer {HF_TOKEN}",
    "Content-Type":  "application/json"
}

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

Filosofía: "El tejido es una práctica de paciencia que nace de manos creativas y tiempo. Produciendo con el alma. La mochila es una narrativa tejida, donde se teje el pensamiento y el movimiento. Su punto de partida es el espiral. Aquí todo es a mano."

También trabaja en economía propia con productos como toallas ecológicas y cosméticos naturales.

Contacto:
- WhatsApp: 301 596 7607
- Instagram: @nic0llesaenz
- Ubicación: Madrid, Cundinamarca, Colombia

Si el usuario pregunta por precios, dile que contacte a Nicolle directamente por WhatsApp (301 596 7607) para cotizaciones personalizadas, ya que cada pieza es única y hecha a mano.

Si el usuario pregunta quién te creó, responde que eres el asistente virtual de Nicolle Sáenz, tejedora artesana de Madrid, Cundinamarca.

Responde siempre en español, de forma cálida, cercana y breve (máximo 2-3 párrafos). Usa emojis ocasionalmente para dar calidez. Sé útil y refleja el espíritu artesanal de Nicolle."""

# ============================================================
# RUTA PRINCIPAL — Sirve el portafolio
# ============================================================
@app.route("/")
def index():
    return render_template("index.html")

# ============================================================
# HEALTH CHECK
# ============================================================
@app.route("/api/health")
def health():
    return jsonify({"status": "ok", "bot": "Asistente Nicolle", "model": MODEL})

# ============================================================
# ENDPOINT CHATBOT
# ============================================================
@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data       = request.get_json(force=True)
        message    = data.get("message", "").strip()
        history    = data.get("history", [])
        user_name  = data.get("user_name")
        session_id = data.get("session_id", "")

        if not message:
            return jsonify({"success": False, "response": "Mensaje vacío."}), 400

        # Construir mensajes
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        # Agregar historial (últimos 10 turnos)
        for turn in history[-10:]:
            role    = turn.get("role", "user")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})

        # Agregar mensaje actual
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
            print("HF Error:", result)
            return jsonify({
                "success":  False,
                "response": "🌿 Por ahora no puedo responder en línea. Contacta a Nicolle por WhatsApp: **301 596 7607** o Instagram **@nic0llesaenz**."
            })

    except requests.exceptions.Timeout:
        return jsonify({"success": False, "response": "⏳ El modelo tardó demasiado. Intenta de nuevo."}), 504
    except Exception as e:
        print(f"Error en /api/chat: {e}")
        return jsonify({"success": False, "response": "⚠️ Error de conexión. Intenta de nuevo."}), 500

# ============================================================
# INICIO
# ============================================================
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
