# Sistema de evaluaciones con proctoring web

Aplicación web modular con Django 5.2, Django REST Framework, plantillas Django, JavaScript nativo, MySQL 8 y ReportLab. Está orientada a Python 3.12.

## Requisitos

- Python 3.12.
- MySQL Server 8 con una base de datos `utf8mb4`.
- Bibliotecas de desarrollo necesarias para compilar `mysqlclient`.
- Navegador moderno con cámara y micrófono para realizar una evaluación. `getUserMedia` requiere HTTPS, excepto en `localhost`.

En Debian/Ubuntu, instala las dependencias de compilación antes de instalar los requisitos Python:

```bash
sudo apt update
sudo apt install build-essential pkg-config python3.12-dev default-libmysqlclient-dev
```

El proyecto no inicia ni instala MySQL automáticamente. El script [database/scripts/create_database.sql](database/scripts/create_database.sql) crea la base; configura usuario y permisos de MySQL por separado.

## Instalación

Desde la raíz del proyecto:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt
cp .env.example .env
```

Edita `.env` y configura una clave secreta, las credenciales de MySQL y los datos SMTP. La aplicación normal usa siempre `django.db.backends.mysql`; no hay selector de SQLite en la configuración de ejecución.

```bash
mysql -u root -p < database/scripts/create_database.sql
cd backend
python manage.py check
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

El superusuario creado queda en el rol administrador. Entra en `http://127.0.0.1:8000/admin/` para crear cuentas de docentes y estudiantes. Usa roles docentes/estudiantes y asigna estudiantes a las evaluaciones desde el editor docente.

## Importación de nóminas

La nómina debe ser un archivo `.xlsx` o `.xls` con las columnas `identificacion`, `nombres`, `apellidos`, `email`, `curso_codigo` y `curso_nombre` en la primera fila. Puedes importarla desde **Admin > Cursos > Importar nómina** o desde la terminal:

```bash
cd backend
python manage.py importar_nomina ruta/al/archivo.xlsx
```

Los estudiantes se identifican por cédula, se actualizan y trasladan al curso de la nómina. Las cuentas nuevas o actualizadas reciben una clave temporal y deben cambiarla antes de acceder al resto del sistema. El resultado se muestra en una tabla del Admin con filtros, impresión y descarga CSV; las claves también se almacenan en la base solo como hash.

Para docentes, usa un archivo `.xlsx` o `.csv` con columnas `Cedula`, `Apellidos`, `Nombres`, `Email`, `Materia(s)` y `Curso(s)`. Materias y cursos pueden separarse con coma o punto y coma; listas de la misma longitud se emparejan por posición. También puedes importar desde **Admin > Cursos > Importar docentes**:

```bash
cd backend
python manage.py importar_docentes ruta/al/archivo.xlsx
```

Las asignaciones se relacionan por docente, materia y curso, y las claves temporales aparecen en el mismo reporte protegido del Admin.

### Personal institucional (docentes y administrativos)

Para cargar a todo el personal con la plantilla institucional (`cedula`, `nombre`, `correo`, `telefono`, `funcion_tutoria`, `atencion_*`, `asignatura`, `curso_paralelo`, `horas_carga`) usa **Admin > Cursos o Usuarios > Importar personal** (solo superusuarios) o:

```bash
python manage.py importar_personal ruta/al/archivo.xlsx
```

- El rol sale de `funcion_tutoria`: tutorías por curso ("3° A", "Inicial 1") y docentes de asignatura quedan como **Docente**; Rector/a, Administrador/a, Secretaría, Inspección, Coordinación, Cámaras y Asistente administrativo quedan como **Administrador**. Rector/a, Administrador/a y Secretaría reciben además acceso de staff. Las palabras clave se editan en `backend/apps/usuarios/personal.py`.
- Las funciones que no se reconocen (por ejemplo DECE o Colectora) y las filas sin cédula se omiten y aparecen en el reporte como "No importado". Las cuentas existentes de estudiantes o superusuarios nunca se modifican.
- La clave inicial de las cuentas nuevas es su cédula y deben cambiarla al ingresar (también el rol Administrador, salvo superusuarios). Reimportar no restablece claves.
- El nombre se separa quitando títulos (Lcda., MSc., etc.): los dos últimos apellidos van al final. Revisa apellidos compuestos en el Admin.
- Si una fila trae asignatura y curso, se crea la asignación docente. Si solo trae asignatura, queda indicada como pendiente en el reporte.

Para SMTP, configura `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS` y `DEFAULT_FROM_EMAIL`. Sin credenciales SMTP válidas, la generación del PDF puede completarse, pero el correo fallará y quedará registrado en los logs.

## Rendir sin cámara

Al crear la evaluación, el docente puede permitirlo a todos o solo a ciertos estudiantes. El estudiante necesita el código que aparece en el panel del docente y en «Resultados». El informe indica que el intento se rindió sin cámara; las incidencias de pestaña, foco y pantalla completa se siguen registrando.

## Capacidad

Probado en MariaDB con 150 estudiantes ingresando, rindiendo (consulta cada 5 s) y entregando a la vez, sin errores. `gunicorn.conf.py` usa un proceso con 16 hilos; si el comando de inicio en Render es `gunicorn config.wsgi` ejecutado desde `backend/` (o con `--chdir backend`) lo lee solo. En el plan gratuito de Render el cuello de botella es el procesador: el cifrado de contraseñas (un solo cifrado por estudiante en su primer ingreso) y el panel al entrar.

## Pruebas

Las pruebas usan una base SQLite `:memory:` mediante un módulo de configuración aislado; nunca usan ni cambian la base configurada para la aplicación.

```bash
cd backend
DJANGO_SETTINGS_MODULE=config.test_settings python manage.py test
python manage.py makemigrations --check --dry-run
```

No uses `config.test_settings` para ejecutar la aplicación o las migraciones de desarrollo/producción. Para validar conexión y migraciones de MySQL, configura el servicio y credenciales reales y ejecuta `python manage.py check` y `python manage.py migrate` sin cambiar `DJANGO_SETTINGS_MODULE`.

## Alcance funcional

- Roles administrador, docente y estudiante; autenticación y permisos por propiedad.
- Evaluaciones con asignación individual, disponibilidad, duración, preguntas de opción múltiple y una opción correcta.
- Un intento por estudiante y evaluación; guardado de respuestas en servidor, recuperación tras recargar, entrega manual y entrega al vencer el plazo.
- Cámara y micrófono solicitados antes de iniciar. Se registran pérdida de foco/visibilidad y cambios de estado de las pistas locales.
- Calificación calculada en el backend. Las respuestas correctas no se envían al navegador del estudiante.
- Análisis configurable, informe PDF privado y un intento de envío SMTP por intento finalizado.

Las señales del navegador son indicadores que requieren revisión contextual. No prueban plagio, no alteran la calificación y no detectan todas las aplicaciones o dispositivos externos. Más detalle en [docs/architecture.md](docs/architecture.md) y [docs/suspicion-scoring.md](docs/suspicion-scoring.md).

## Configuración sensible

No publiques `.env`, informes privados, volcados de base de datos ni credenciales SMTP. En producción, sirve el sitio sobre HTTPS, configura `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, cookies seguras y almacenamiento privado para PDFs. El servidor de desarrollo de Django no es para producción.

## Licencia

Software propietario. Copyright (c) 2026 Samuel Bazurto. **Todos los derechos reservados.** El código es visible, pero ejecutarlo, instalarlo, copiarlo, modificarlo, distribuirlo o usarlo para evaluar a personas requiere una autorización escrita y firmada del autor (y el pago que en ella se pacte). Consulta los términos completos en [LICENSE](LICENSE).