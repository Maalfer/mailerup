# HTTP → HTTPS
server {
    listen 80;
    listen [::]:80;
    server_name newsletter.example.com;
    return 301 https://$host$request_uri;
}

# HTTPS — MailerUp NATIVO (Django uvicorn :8100 + SPA dist) con Cloudflare Origin Certificate
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name newsletter.example.com;

    # Cloudflare Origin Certificate (válido hasta 2041)
    ssl_certificate     /etc/nginx/ssl/example.com/origin.crt;
    ssl_certificate_key /etc/nginx/ssl/example.com/origin.key;

    # Restaurar la IP del VISITANTE detrás de Cloudflare (CWE-799). Sin esto
    # $remote_addr —y el último tramo de X-Forwarded-For que añade $proxy_add_-
    # x_forwarded_for— es la IP de SALIDA de Cloudflare, compartida por muchos
    # visitantes: el throttle de login/alta (NUM_PROXIES=1, ver settings/base.py)
    # agruparía a todos esos visitantes en un solo cubo y un atacante sin cuenta
    # podría agotarlo (10/min) dejando a terceros sin login o sin alta, además de
    # multiplicar su propio presupuesto de fuerza bruta por cada IP de salida.
    # Con real_ip, $remote_addr vuelve a ser el visitante y NUM_PROXIES=1 sigue
    # siendo correcto. set_real_ip_from SOLO confía en los rangos oficiales de
    # Cloudflare (https://www.cloudflare.com/ips/): una conexión directa que
    # forje CF-Connecting-IP no viene de esos rangos y el header se ignora.
    set_real_ip_from 173.245.48.0/20;
    set_real_ip_from 103.21.244.0/22;
    set_real_ip_from 103.22.200.0/22;
    set_real_ip_from 103.31.4.0/22;
    set_real_ip_from 141.101.64.0/18;
    set_real_ip_from 108.162.192.0/18;
    set_real_ip_from 190.93.240.0/20;
    set_real_ip_from 188.114.96.0/20;
    set_real_ip_from 197.234.240.0/22;
    set_real_ip_from 198.41.128.0/17;
    set_real_ip_from 162.158.0.0/15;
    set_real_ip_from 104.16.0.0/13;
    set_real_ip_from 104.24.0.0/14;
    set_real_ip_from 172.64.0.0/13;
    set_real_ip_from 131.0.72.0/22;
    set_real_ip_from 2400:cb00::/32;
    set_real_ip_from 2606:4700::/32;
    set_real_ip_from 2803:f800::/32;
    set_real_ip_from 2405:b500::/32;
    set_real_ip_from 2405:8100::/32;
    set_real_ip_from 2a06:98c0::/29;
    set_real_ip_from 2c0f:f248::/32;
    real_ip_header CF-Connecting-IP;

    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;
    ssl_prefer_server_ciphers off;
    ssl_session_cache   shared:SSL:10m;
    ssl_session_timeout 1d;
    ssl_session_tickets off;

    # SPA compilado (Vite)
    root /opt/mailerup/frontend/dist;
    index index.html;

    # Necesario para imports CSV/TXT y subida de recursos (adjuntos hasta 25 MB)
    client_max_body_size 25M;

    # API, admin, estáticos de Django, endpoints públicos de tracking y recursos.
    location ~ ^/(api|admin|static|u|o|c|oa|ca|subscribe|verify-subscription|recurso)(/|$) {
        proxy_pass         http://127.0.0.1:8100;
        proxy_http_version 1.1;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto https;
        proxy_set_header   Connection        "";
        proxy_read_timeout 120s;
        proxy_send_timeout 120s;
    }

    # Assets con hash de contenido (Vite): cache inmutable y, si el fichero no
    # existe, 404 en vez de caer al index.html. Devolver el index.html (HTML) para
    # una URL .js/.css hace que un CDN por delante (p.ej. Cloudflare) cachee HTML
    # para esa URL y rompa la SPA tras un despliegue.
    location /assets/ {
        try_files $uri =404;
        expires 1y;
        add_header Cache-Control "public, immutable";
    }

    # SPA (routing en cliente)
    location / {
        try_files $uri $uri/ /index.html;
    }
}
