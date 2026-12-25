# AGENTS.md

Convención reciente (Cursor, OpenAI Codex, Cline, etc.): los agentes leen este archivo para entender el repo. Mantiene paridad con `CLAUDE.md` pero más compacto.

## ¿Qué es Mailerup?

App web autoalojada de newsletter: suscriptores, editor WYSIWYG, envío SMTP/API, tracking, programación, analíticas (campañas y automatizaciones), roles admin/usuario.

## Stack

- Backend: Django 6 + DRF + **PostgreSQL** + JWT (cookies HttpOnly), scheduler in-process (sin Redis).
- Frontend: React 19 + Vite + Tailwind + Tiptap.
- Envío: solo SMTP (preset por proveedor). Sin integraciones por API (Brevo/SendGrid eliminadas a propósito).
- **Despliegue: NATIVO** (PostgreSQL + systemd/uvicorn + nginx del host). Sin Docker desde **2026-06-15**: los ficheros Docker (`docker-compose.yml`, `DOCKER.md`, `Dockerfile` x2, `.dockerignore` x2, `.env.example` de raíz) se **eliminaron** en la limpieza de 2026-12-25 (recuperables del historial git). Ver `deploy/README.md`.

## Despliegue y actualización (clave)

Producción en `/opt/mailerup` (VPS Ubuntu, 1 GB RAM + swap). App como servicio systemd `mailerup.service` (`uvicorn mailerup.asgi:application`, **1 worker**, `127.0.0.1:8100`), PostgreSQL 16 nativo, nginx del host sirve el SPA (`/var/www/mailerup/dist`, NO `frontend/dist`) y hace proxy a uvicorn.

```bash
# Backend (en la VPS): sincroniza repo, pip, migrate, collectstatic, reinicia el servicio.
bash /opt/mailerup/update.sh          # hace pg_dump de backup antes de actualizar
DJANGO_SETTINGS_MODULE=mailerup.settings.production /opt/mailerup/backend/venv/bin/python manage.py createsuperuser

# Frontend: COMPILA EN LOCAL y sube el dist (NUNCA compiles Vite en la VPS: 1 GB RAM → OOM).
cd frontend && npm ci && npm run build
rsync -az --delete frontend/dist/ usuario@vps:/var/www/mailerup/dist/
```

- El código se despliega **desde GitHub**: `update.sh` hace `git pull --ff-only origin <rama>`. **Todo cambio debe commitearse y pushearse a `origin/main`** o no llegará a la VPS.
- **`backend/.env`** (gitignored, uno por VPS): secretos Django + `DATABASE_URL=postgres://…@127.0.0.1:5432/mailerup` + `SMTP_*` (Postfix del host, `SMTP_HOST=127.0.0.1`) + `ALLOWED_HOSTS`, `PUBLIC_BASE_URL`, `CSRF_TRUSTED_ORIGINS`. Variables nuevas → default en `settings/base.py` + documentar en `backend/.env.example`.
- Las **credenciales SMTP viven en `.env`** (no en la BD): se escriben con `update_env()` (allowlist `SMTP_*`, rechaza `\n`/`\r`) y se leen con `smtp_config_from_env()`.
- El `.env` de la raíz era **legado de Docker**: eliminado en la limpieza de 2026-12-25 (copia en `/root/mailerup-legacy-docker-env.txt` en la VPS). En nativo solo se usa `backend/.env`.
- Desarrollo local: `cd backend && python manage.py runserver` (settings `development`, SQLite).

## Mapa de apps Django

| App            | Responsabilidad                                                                             |
| -------------- | ------------------------------------------------------------------------------------------- |
| `accounts`     | Auth JWT por cookie, roles (`is_staff`), CRUD usuarios admin, API keys, presets proveedor+DNS |
| `subscribers`  | **Grupos** (`SubscriberList`) y suscriptores (uno por grupo), import/export CSV, mover/bulk  |
| `campaigns`    | CRUD campañas, send/schedule/pause/resume/duplicate, A/B, exclusiones, scheduler + recursos  |
| `analytics`    | Tracking open/click (campañas y automatizaciones) + unsubscribe firmado, KPIs, entregabilidad|
| `automations`  | Secuencias por formulario: pasos, enrolamientos, envíos y métricas por paso                  |
| `integrations` | `SMTPSender`, `NullSender` (`get_sender`)                    |
| `forms`        | Formularios de suscripción (label `subscription_forms`) + doble opt-in / verificación        |

**Inquilino compartido**: los datos cuelgan del primer admin (`get_admin_user()`); los usuarios autenticados comparten suscriptores/campañas (intencionado). El alcance real de la compartición es **todo el panel salvo la gestión de usuarios**: un no-admin ve y opera suscriptores, campañas, analíticas, entregabilidad, formularios, automatizaciones, almacenamiento y ajustes (así lo muestran el menú `Layout.jsx` y las rutas; solo `/users` va tras `RequireAdmin`, y en el backend solo usuarios/API-keys/db-export son `IsAdminUser`). Las credenciales SMTP y los campos `ADMIN_ONLY_FIELDS` son la excepción: un no-admin los hereda en lectura vía `get_sender()` pero no puede escribirlos. Si algún día se decide restringir automatizaciones/recursos a admins, es una decisión de producto: declarar `permission_classes` explícitos en esos ViewSets y ocultar sus rutas en el frontend.

## Modelo de seguridad (PRIORIDAD MÁXIMA — no romper)

Los 8 invariantes están en `CLAUDE.md`. En resumen:

1. **Nadie se registra solo**: sin endpoint público de alta; las cuentas las crea un admin (`POST /api/auth/users/`, `IsAdminUser`) o `createsuperuser`. Nunca reintroducir `register`/`AllowAny`.
2. **API privada por defecto** (`IsAuthenticated`). Los únicos `AllowAny` legítimos: login/refresh/logout, alta pública de suscriptores (`/subscribe`, solo recibe), públicos firmados (`/u /o /c /oa /ca`, confirmación, `/recurso`).
3. **Secretos `write_only`**: `smtp_password` nunca se devuelven (solo flags `*_set`). Provider/SMTP/footer solo los edita un admin.
4. **Escalada cerrada**: `email`/`is_admin` read-only en `MeView`; no borrar/degradar al último admin.
5. **Aislamiento por propietario** en serializers (queryset acotado en `get_fields()`, evita IDOR/CWE-639).
6. **Entrada pública siempre escapada** (`django.utils.html.escape`); color validado a hex.
7. **No inyectar en `.env`** (allowlist `SMTP_*`, sin saltos de línea).
8. **Rate-limiting** por `throttle_scope` (login 10/min, subscribe 30/min). El login del admin de Django (`/admin/login/`) pasa por el mismo scope `login` (`throttled_admin_login`); no añadas otra ruta de login sin el scope `login`. La reactivación de bajas/rebotes (`/verify-subscription/`) exige POST del titular (el GET solo muestra la página intermedia); no reintroducir cambios de estado en GET para suscriptores no activos. Borrar suscriptores registra el email en `DeletedSubscriber` (supresión): sus tokens viejos mueren y `/subscribe` no les envía correos. Valores con función de seguridad (Message-ID de los envíos, boundary MIME) se generan con `secrets`, nunca con `random`/`make_msgid`.

## Reglas que respetar

1. **Postgres en prod** (vía `DATABASE_URL`); SQLite solo en local. **Sin Redis** (Celery EAGER + thread scheduler); uvicorn con **1 worker** (el scheduler in-process debe correr en una única instancia).
2. **Tokens públicos firmados** con `django.core.signing`. Nunca exponer UUIDs en URLs de email (`make_*_token`).
3. **`from_email` alineado con `smtp_user`** (UI auto-sincroniza, `SMTPSender` lo fuerza a nivel envelope).
4. **Provider/footer compartidos**: los configura el primer admin; no-admins heredan la config (no los secretos) vía `get_sender()`.
5. **Roles**: `is_staff` = admin (`RequireAdmin` front + `IsAdminUser` back). No introducir un campo `role`. Las API keys llevan `created_by`: el borrado/desactivación/descenso de su creador las revoca (offboarding completo de e2e25e8).
6. **Datos sensibles fuera del repo**: `backend/.env`, `.env` raíz, `db.sqlite3` ignorados.

## Compatibilidad con `update.sh` (obligatorio)

- Migraciones **solo aditivas** por release (campos con `default=`/`blank=True`, tablas nuevas). Renombrar = dos releases. Nunca `squashmigrations` sin avisar.
- Dependencia Python nueva → `requirements.txt`. Paquete npm nuevo → `package.json` + `package-lock.json` sincronizado (si no, `npm ci` rompe el build local).
- No romper endpoints/serializers existentes (campos nuevos `read_only`/`required=False`).
- Variables de entorno nuevas → default en `settings/base.py` + documentar en `backend/.env.example`.

## Antes de hacer commit

- `python manage.py check` → 0 issues (en la VPS: `DJANGO_SETTINGS_MODULE=mailerup.settings.production venv/bin/python manage.py check`).
- Si tocas modelos: `python manage.py makemigrations` (verifica `default=`/`blank=True`).
- Verificar que no se cuela `.env`, `db.sqlite3` ni `node_modules` (`git status`).
- **Commit + push a `origin/main`** (fuente de verdad del despliegue).

## Documentación adicional

- `deploy/README.md` — **despliegue NATIVO actual** (systemd + nginx del host + Postgres nativo).
- `CLAUDE.md` — contexto operativo extenso para asistentes IA (incluye los 8 invariantes de seguridad).
- `README.md` — público (capturas, funcionalidades).
