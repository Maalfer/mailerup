<p align="center">
  <img src="logo-fondo-blanco.png" alt="MailerUp" width="120" />
</p>

# MailerUp

**Versión 1.3.0**

Plataforma autoalojada de newsletter al estilo MailerLite/Mailchimp: gestiona suscriptores, crea correos con un editor enriquecido, envíalos al instante o prográmalos, y mide aperturas y clics. Pensada para correr en una VPS modesta (despliegue **nativo**: PostgreSQL + systemd/uvicorn + nginx — ver [`deploy/README.md`](deploy/README.md)) con SMTP de tu hosting o Postfix local (Raiola, Gmail, Outlook, IONOS…), sin depender de servicios externos de pago.

## Capturas de pantalla

### Login
<p align="center">
  <img src="docs/screenshots/login.png" alt="Pantalla de login" width="480" />
</p>

Pantalla de acceso limpia con el logo de la app. Autenticación mediante JWT almacenado en cookies HttpOnly — sin tokens expuestos en el navegador.

---

### Analíticas (modo oscuro)
![Analíticas](docs/screenshots/analiticas.png)

Panel de analíticas con KPIs globales: suscriptores activos, correos enviados, tasa media de apertura y de clic. La tabla inferior muestra el rendimiento desglosado por campaña. Soporte completo de **modo oscuro** activable desde el sidebar con un clic.

---

### Formularios — código embed
![Formulario embed](docs/screenshots/formulario-embed.png)

Desde la sección **Formularios** se genera un snippet HTML listo para pegar en cualquier web. El modal muestra el código y una vista previa en tiempo real del formulario. Al suscribirse, el visitante recibe un email de verificación automático antes de entrar en la lista.

---

### Automatizaciones — crear secuencia
![Crear automatización](docs/screenshots/automatizacion-crear.png)

Crea una automatización y vincúlala a un formulario de suscripción. Cada formulario puede tener su propia secuencia de bienvenida independiente.

---

### Automatizaciones — editor de paso
![Editor de paso](docs/screenshots/automatizacion-paso.png)

Cada paso de la secuencia se edita con el mismo editor rico (Tiptap) que las campañas: formato completo, alineación, imágenes, enlaces y variables de personalización (`{{first_name}}`, etc.). Se configura el retraso de envío en horas o días desde la suscripción.

---

### Automatizaciones — vista de secuencia
![Secuencia de pasos](docs/screenshots/automatizacion-secuencia.png)

Vista de la secuencia completa con todos los pasos ordenados, el delay de cada uno y botones ↑↓ para reordenarlos. El paso 1 se envía de forma inmediata, el 2 a los 2 días (48h), el 3 a los 3 días (72h), etc.

---

## Stack

- **Backend**: Django 6 + Django REST Framework + PostgreSQL + JWT (cookies HttpOnly)
- **Frontend**: React 19 + Vite + Tailwind CSS + Tiptap (editor WYSIWYG)
- **Envío**: solo SMTP (genérico o ~15 presets preconfigurados); MailerUp no se conecta a proveedores de email por API
- **Programación**: hilo de scheduler in-process (sin Celery worker ni Redis necesarios)
- **Despliegue**: NATIVO (systemd + uvicorn + nginx del host + PostgreSQL; sin Docker desde 2026-06-15)

## Funcionalidades

- Roles **admin** / usuario normal con `Gestión de usuarios` (admin-only)
- Suscriptores con import/export CSV
- Editor WYSIWYG (negrita, cursiva, listas, enlaces, imágenes, toggle de espaciado)
- **Modo HTML**: en el editor de campañas puedes alternar entre el editor visual y un editor de **HTML en crudo** para construir correos completos basados en tablas con tus propios estilos en línea (`style="…"`), con **plantilla de ejemplo** responsive de un clic y vista previa fiel. Al enviar, el pie de baja y el pixel de seguimiento se inyectan **dentro** del documento (antes de `</body>`); si incluyes tu propio `{{unsubscribe_url}}`, se respeta tu maquetación sin añadir un segundo pie
- Enlace al **repositorio en GitHub** accesible desde la pantalla de login y el pie del panel
- Inserción de pie de correo + botón "Darse de baja" con un clic
- Programación de envíos a fecha futura
- Pestañas **Borradores · Bandeja de salida · Programados**
- Analíticas de campañas **y de automatizaciones** (aperturas, clics, sin abrir, top enlaces, detalle por destinatario y por paso)
- Endpoints públicos firmados para baja (`/u/`), tracking de campañas (`/o/`, `/c/`) y de automatizaciones (`/oa/`, `/ca/`)
- 20 proveedores de email con presets DNS (SPF/DKIM/DMARC) específicos por proveedor
- Email de prueba con diagnóstico claro (auth fail, host inválido, SPF, etc.)
- **API keys** (admin-only, `Authorization: Bearer <key>`) para control programático completo, pensadas también para dar acceso a un asistente IA como Claude:
  - Alta de suscriptores desde sistemas externos: `POST /api/public/subscribers/` (alta directa, sin doble opt-in; admite `list` para elegir el grupo)
  - **Gestión completa de campañas**: `/api/campaigns/` (crear, editar, listar, borrar) y sus acciones — `send`, `schedule`, `unschedule`, `pause`, `resume`, `send_test`, `exclude`, `duplicate`, `preview`

  La clave se muestra una sola vez al crearla y solo se guarda su hash; equivale en permisos a la cuenta admin, así que trátala como una contraseña
- Backup de DB descargable (admin-only)

## Despliegue (nativo)

El despliegue es **NATIVO** en la VPS: PostgreSQL nativo, backend como servicio `systemd` (`mailerup.service`, uvicorn ASGI en `127.0.0.1:8100`) y nginx del host, que sirve el SPA (`/var/www/mailerup/dist`) y hace proxy a uvicorn. Sin Docker desde 2026-06-15. Guía completa: [`deploy/README.md`](deploy/README.md).

```bash
# Backend
git clone https://github.com/Maalfer/mailerup.git /opt/mailerup
cd /opt/mailerup/backend
python3 -m venv venv && venv/bin/pip install -r requirements.txt
cp .env.example .env   # SECRET_KEY, ALLOWED_HOSTS, PUBLIC_BASE_URL, SMTP…
venv/bin/python manage.py migrate && venv/bin/python manage.py collectstatic --no-input
systemctl enable --now mailerup   # unidad de referencia en deploy/mailerup.service

# Primer admin
DJANGO_SETTINGS_MODULE=mailerup.settings.production venv/bin/python manage.py createsuperuser

# Frontend: COMPILA EN LOCAL y sube el dist (en la VPS, 1 GB RAM → OOM)
cd frontend && npm ci && npm run build
rsync -az --delete frontend/dist/ usuario@vps:/var/www/mailerup/dist/
```

> ⚠️ **Rate-limit y `NUM_PROXIES`**: el throttle de login/alta identifica al cliente con el tramo N-ésimo (desde el final) de `X-Forwarded-For`. Con Cloudflare delante, el nginx del host restaura la IP real del visitante (`set_real_ip_from` + `real_ip_header CF-Connecting-IP`, ver `deploy/newsletter.example.com`) y `NUM_PROXIES=1` es correcto. Si algún día quitas esa restauración de IP, revisa este valor: sin ella la clave del throttle sería la IP de salida de Cloudflare y todos los visitantes compartirían cubo — un atacante podría bloquear el login de terceros. Más detalle en `backend/.env.example` y `deploy/README.md`.

## Actualizar

```bash
cd /opt/mailerup
bash update.sh
```

`update.sh` hace, en orden: **backup** de la BD (`pg_dump`) → `git pull --ff-only origin <rama>` → `pip install` → `migrate` → `collectstatic` → reinicio del servicio `mailerup`. La BD no se toca (Postgres nativo persiste). Opciones: `--branch NAME`, `--no-backup`, `--no-git`, `--no-pip`.

> ⚠️ **Importante**: `update.sh` sincroniza con `origin`. Sube **siempre** tus cambios a GitHub **antes** de actualizar. No edites código directamente en la VPS sin commitear y pushear: la próxima ejecución lo revertiría.

El **frontend no se recompila en la VPS** (1 GB de RAM: el build de Vite agota la memoria y cuelga la VPS). Compílalo en tu máquina y sube el `dist/` con rsync (ver arriba).

### Restaurar un backup

```bash
sudo -u postgres pg_restore -d mailerup --clean --if-exists /opt/mailerup/backups/mailerup_AAAAMMDD_HHMMSS.dump
```

## Variables de entorno

- **`backend/.env`** — secretos de Django: `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS`, `PUBLIC_BASE_URL` (URL pública para los enlaces de los emails) y la config SMTP. Ver `backend/.env.example`. Está en `.gitignore` y **no se sube** al repo.

## Licencia

MailerUp está publicado bajo la licencia **MIT**. Copyright (c) 2026 Maalfer. Consulta el archivo [LICENSE](LICENSE) para el texto completo.
