#!/bin/bash
# Vigilante de la cola de correo Postfix: detecta atascos temprano y avisa.
# Pensado para que los atascos tipo "2.700 mensajes reintentando durante
# semanas" no vuelvan a pasar inadvertidos. No borra nada: solo observa,
# registra en el journal y avisa por correo (con anti-rebote de avisos).
#
# Umbrales (mensajes en cola):
THRESH_WARN=100
THRESH_CRIT=500
# No repetir el aviso del mismo nivel antes de 1 hora:
ALERT_COOLDOWN=3600
STATE_DIR=/var/lib/mailqueue-watch
ALERT_EMAIL=mario@elrincondelhacker.es

set -u
mkdir -p "$STATE_DIR"

COUNT=$(postqueue -p 2>/dev/null | grep -c '^[0-9A-F]')
TS=$(date '+%F %T')

# ── Comprobaciones extra de sostenibilidad ──────────────────────────────────
HB="/opt/mailerup/backend/data/scheduler_heartbeat.json"
HB_AGE=""
if [ -f "$HB" ]; then
    HB_TS=$(python3 -c "import json,time;print(json.load(open('$HB'))['ts'])" 2>/dev/null || echo 0)
    HB_AGE=$(( $(date +%s) - ${HB_TS%.*} ))
else
    HB_AGE=-1  # nunca escrito
fi
HB_ALERT=$( [ "$HB_AGE" = "-1" ] && echo "nunca" || echo "${HB_AGE}s" )

THROTTLE_JSON="/opt/mailerup/backend/data/smtp_throttle.json"
LOCAL_PAUSED=$(python3 -c "
import json,time
try:
    d=json.load(open('$THROTTLE_JSON')).get('__local__',{})
    print('SI' if time.time() < float(d.get('until',0)) else 'no')
except Exception:
    print('?')
" 2>/dev/null)

STUCK_CAMPAIGNS=$(sudo -u postgres psql mailerup -At -c "SELECT count(*) FROM campaigns_campaign WHERE status='sending' AND updated_at < now() - interval '3 days';" 2>/dev/null || echo "?")

if [ "$COUNT" -ge "$THRESH_CRIT" ] || [ "$HB_AGE" != "-1" ] && [ "$HB_AGE" -ge 900 ] 2>/dev/null || [ "$LOCAL_PAUSED" = "SI" ] || [ "${STUCK_CAMPAIGNS:-0}" -ge 1 ] 2>/dev/null; then
    LEVEL=CRIT
    LAST="$STATE_DIR/last_crit"
elif [ "$COUNT" -ge "$THRESH_WARN" ]; then
    LEVEL=WARN
    LAST="$STATE_DIR/last_warn"
else
    LEVEL=OK
fi

if [ "$LEVEL" = "OK" ]; then
    # Solo registra; sin ruido si está sano.
    logger -t mailqueue-watch "OK cola=$COUNT hb=$HB_ALERT local=$LOCAL_PAUSED stuck=$STUCK_CAMPAIGNS"
    exit 0
fi

NOW=$(date +%s)
LAST_TS=$(cat "$LAST" 2>/dev/null || echo 0)
if [ "$NOW" -lt $((LAST_TS + ALERT_COOLDOWN)) ]; then
    logger -t mailqueue-watch "$LEVEL cola=$COUNT (aviso ya enviado hace <1h, no se repite)"
    exit 0
fi

logger -t mailqueue-watch "$LEVEL cola=$COUNT — enviando aviso"

THROTTLE=$(cat /opt/mailerup/backend/data/smtp_throttle.json 2>/dev/null || echo "{}")
TOP=$(mailq 2>/dev/null | awk '/^[0-9A-F][0-9A-F]/{id=$1} /^[[:space:]]+[a-zA-Z0-9._%+-]+@/{d=$NF; sub(/^.*@/,"",d); print d}' | sort | uniq -c | sort -rn | head -5)

{
    echo "Comprobaciones de salud del correo (nivel $LEVEL). Fecha: $TS"
    echo ""
    echo "- Cola de Postfix: $COUNT mensajes (umbrales WARN=$THRESH_WARN / CRIT=$THRESH_CRIT)"
    echo "- Heartbeat del scheduler de MailerUp: $HB_ALERT (alerta si >=900s)"
    echo "- Circuito SMTP local (postfix caído): $LOCAL_PAUSED"
    echo "- Campañas atascadas en 'sending' >3 días: $STUCK_CAMPAIGNS"
    echo ""
    echo "--- Top dominios en cola ---"
    echo "$TOP"
    echo ""
    echo "--- Circuito por proveedor (throttle) ---"
    echo "$THROTTLE"
    echo ""
    echo "Revisar con: mailq | head -50  ;  journalctl -u postfix -u mailerup --since today | grep -iE 'error|critical|throttle' | tail -30"
} | /usr/sbin/sendmail -f root@"$(hostname -d)" "$ALERT_EMAIL" 2>/dev/null

echo "$NOW" > "$LAST"
