# Bot de letras (YouTube → Telegram)

Le mandas links de YouTube y te devuelve la transcripción de la letra (Whisper, local).

## Instalación
1. Instala **ffmpeg** (`sudo apt install ffmpeg` / `brew install ffmpeg`) y Python 3.10+.
2. `pip install -r requirements.txt`
3. Crea el bot con [@BotFather](https://t.me/BotFather) y copia el token.

## Uso
```bash
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export WHISPER_LANG=es          # opcional; vacío = autodetectar idioma
export WHISPER_MODEL=small      # tiny/base (rápido) … medium/large-v3 (más preciso)
python bot.py
```
Envía uno o varios links en un mensaje (o varios mensajes); se procesan en orden.

Notas: la letra es una transcripción automática (puede tener errores, sobre todo con música fuerte).
Límite por defecto de 15 min por video (`MAX_DURATION_SEC`).
