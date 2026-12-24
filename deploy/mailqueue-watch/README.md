
# MailQueue Watch — vigilante de salud de correo

Instalado en el VPS como:

- `/usr/local/sbin/check_mailqueue.sh` (copia de `check_mailqueue.sh` de esta carpeta)
- `/etc/systemd/system/check_mailqueue.service` y `.timer` (cada 15 min)

Comprueba y avisa por correo a `mario@elrincondelhacker.es` cuando:

- la cola de Postfix supera 100 (WARN) o 500 (CRIT) mensajes;
- el heartbeat del scheduler de MailerUp (`backend/data/scheduler_heartbeat.json`)
  envejece más de 15 min (hilo muerto o proceso colgado);
- el circuito SMTP local está en pausa (postfix caído / auth rota);
- hay campañas atascadas en estado `sending` más de 3 días.

Los avisos tienen anti-rebote de 1 hora por nivel. No borra ni retiene nada:
solo observa y avisa.
