# Gunicorn lo lee automáticamente (desde la carpeta donde se inicia).
# Con hilos, una petición lenta (cifrar una clave, enviar un correo) no detiene a los
# demás estudiantes. Un solo proceso cabe en el plan gratuito de Render (512 MB).
worker_class = "gthread"
workers = 1
threads = 16
timeout = 120
# Mayor que el de los balanceadores, para que no cierren conexiones que el navegador reutiliza.
keepalive = 75
backlog = 2048
