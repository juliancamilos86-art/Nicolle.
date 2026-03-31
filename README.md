# 🌀 Portafolio Nicolle Sáenz — Deploy en Render

## Estructura del proyecto
```
nicolle_deploy/
├── app.py              ← Backend Flask + API chatbot
├── requirements.txt    ← Dependencias Python
├── Procfile            ← Comando de inicio para Render
├── render.yaml         ← Config automática de Render
└── templates/
    └── index.html      ← Portafolio completo con chatbot
```

---

## 🚀 Pasos para desplegar en Render

### 1. Subir a GitHub
```bash
# En tu computador, crea una carpeta y sube estos archivos
git init
git add .
git commit -m "Portafolio Nicolle - Deploy inicial"
git remote add origin https://github.com/TU_USUARIO/nicolle-portfolio.git
git push -u origin main
```

### 2. Crear servicio en Render
1. Ve a **https://render.com** y crea una cuenta
2. Click en **"New +"** → **"Web Service"**
3. Conecta tu repositorio de GitHub
4. Configura así:
   - **Name:** `nicolle-portfolio`
   - **Environment:** `Python 3`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 60`
   - **Plan:** Free

### 3. Variables de entorno en Render
En el panel de Render → **Environment** → agrega:
```
HF_TOKEN = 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
```

### 4. Deploy
- Click **"Create Web Service"**
- Render construye y despliega automáticamente
- En ~2 minutos tendrás la URL: `https://nicolle-portfolio.onrender.com`

---

## ✅ Lo que incluye

- **Portafolio completo** con diseño azul/dorado
- **Símbolos ancestrales SVG** estilo imagen 2 (soles, espirales, grecas)
- **WhatsApp flotante** con pulso verde vivo
- **Chatbot IA** con sol giratorio — usa Llama 3.1 8B de HuggingFace
- **Memoria de sesión** (recuerda el nombre del usuario)
- **Sugerencias rápidas** de preguntas
- **Responsive** para móvil

---

## 🤖 Modelo IA
- **Modelo:** `meta-llama/Llama-3.1-8B-Instruct`
- **API:** HuggingFace Router
- **Token:** configurado en variables de entorno

---

## 📞 Contacto de Nicolle
- WhatsApp: 301 596 7607
- Instagram: @nic0llesaenz
- Ubicación: Madrid, Cundinamarca, Colombia
