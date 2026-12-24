# Despliegue NATIVO (sin Docker)

Desde 2026-06-15 MailerUp se ejecuta de forma nativa sobre la VPS (no con Docker).
Esta carpeta contiene los ficheros de referencia de ese despliegue.

| Fichero | Destino en la VPS | Qué es |
|---|---|---|
| `mailerup.service` | `/etc/systemd/system/mailerup.service` | Servicio systemd que corre la app (uvicorn ASGI, 1 worker, puerto 8100) |
| `newsletter.example.com` | `/etc/nginx/sites-available/newsletter.example.com` | Vhost nginx del host: sirve el SPA (`dist`) y hace proxy a uvicorn |

## Arquitectura

```
Cloudflare (TLS) ──► nginx del HOST (443) ──┬─ /                → /var/www/mailerup/dist (SPA)
                                            └─ /api /admin /static
                                               /u /o /c /oa /ca
                                               /subscribe /verify-subscription
                                               /recurso          ──► 127.0.0.1:8100 (uvicorn)
                                                                       │
                                                          systemd: mailerup.service
                                                                       │
                                                          PostgreSQL 16 nativo (127.0.0.1:5432)
```

- **Python**: venv en `/opt/mailerup/backend/venv` (Python 3.12, Django 6).
- **DB**: PostgreSQL 16 nativo. Conexión por `DATABASE_URL` en `backend/.env`.
- **SMTP**: Postfix del host (`SMTP_HOST=127.0.0.1`).
- **Estáticos**: whitenoise (vía uvicorn). **Media**: `/opt/mailerup/backend/media/`.

## Cloudflare y la IP del visitante (importante para el rate-limit)

La cadena documentada es `Cloudflare (TLS) → nginx del HOST → uvicorn`. Detrás de
Cloudflare, la conexión TCP que nginx ve viene de una **IP de salida de Cloudflare**,
compartida por muchos visitantes. El throttle de la app (login 10/min, subscribe
30/min; ver `CLAUDE.md` regla 8 y `backend/mailerup/settings/base.py`) identifica al
cliente con `NUM_PROXIES=1` (último tramo de `X-Forwarded-For`, que es lo que nginx
añade desde `$remote_addr`).

Por eso el vhost embarcado (`newsletter.example.com`) incluye el bloque
`set_real_ip_from <rangos de Cloudflare>` + `real_ip_header CF-Connecting-IP`: nginx
restaura la dirección del visitante y `NUM_PROXIES=1` sigue siendo correcto. **No
quites ese bloque** si sirves la app detrás de Cloudflare (rangos oficiales:
<https://www.cloudflare.com/ips/> — revísalos si Cloudflare los actualiza):

- Sin restauración, un atacante sin cuenta agota el cubo compartido (10/min) y
  deja sin login/alta a los visitantes que salgan por esa misma IP de Cloudflare,
  además de conseguir más intentos de fuerza bruta por cada IP de salida.
- Si cambias la topología (nuevo proxy delante, Cloudflare Enterprise con proxy
  intermedio, etc.), cuenta **todos los saltos de proxy de confianza** y ajusta
  `NUM_PROXIES` en `backend/.env` (ver `backend/.env.example`). Subirlo sin más no
  vale: si el último salto no es de confianza, un cliente que llegue directo al
  origen puede forjar `X-Forwarded-For` y elegir su clave de throttle.
- El bloque `set_real_ip_from` solo confía en IPs de los rangos de Cloudflare: una
  conexión directa que forje `CF-Connecting-IP` no viene de esos rangos y el header
  se ignora.

## Instalación desde cero (resumen)

```bash
# 1. PostgreSQL
sudo apt-get install -y postgresql postgresql-client
sudo -u postgres psql -c "CREATE ROLE mailerup LOGIN PASSWORD '...';"
sudo -u postgres createdb -O mailerup mailerup
#   (restaurar dump si migras: pg_restore -d mailerup backup.dump)

# 2. App
cd /opt/mailerup/backend
python3 -m venv venv
venv/bin/pip install -r requirements.txt
#   backend/.env: DATABASE_URL=postgres://mailerup:...@127.0.0.1:5432/mailerup, SMTP_HOST=127.0.0.1, ...
DJANGO_SETTINGS_MODULE=mailerup.settings.production venv/bin/python manage.py migrate
DJANGO_SETTINGS_MODULE=mailerup.settings.production venv/bin/python manage.py collectstatic --noinput

# 3. Servicio
sudo install -m 644 deploy/mailerup.service /etc/systemd/system/mailerup.service
sudo systemctl daemon-reload && sudo systemctl enable --now mailerup

# 4. Frontend (COMPILAR EN LOCAL, nunca en la VPS)
#   en tu máquina:
cd frontend && npm ci && npm run build
rsync -az --delete frontend/dist/ usuario@vps:/var/www/mailerup/dist/

# 5. nginx
sudo install -m 644 deploy/newsletter.example.com /etc/nginx/sites-available/newsletter.example.com
sudo ln -s ../sites-available/newsletter.example.com /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

## Actualizaciones

- **Backend**: `bash /opt/mailerup/update.sh` (git pull → pip → migrate → collectstatic → restart).
- **Frontend**: build local + `rsync` del `dist/` (ver arriba). **Nunca compilar Vite en la VPS** (1 GB de RAM → OOM).

> ⚠️ La VPS tiene 1 GB de RAM y un swapfile de 2 GB (`/swapfile`). El build del frontend
> se hace fuera de la máquina por eso.
