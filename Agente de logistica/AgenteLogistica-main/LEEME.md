# Agente SIE – Perfil Logística (SEGCAL)

GE703 Sistemas Integrados Empresariales – UNI · Grupo 3.
Asistente de chat para la persona de Logística. **SmartClic sigue siendo el sistema oficial**: el agente lee documentos,
calcula reglas y avisa; todo lo que guarda lo confirma una persona.

## Qué incluye esta versión (etapas 1 a 6 del plan, sin la 7)
- Chat con OpenAI y **herramientas de solo lectura**; **tags** (botones) que llaman directo al backend.
- **PDF → tabla revisada → guardar → Excel** para OC y guías, con **revisión de datos de la guía** (F4).
- Lector compartido opcional para imágenes y Excel/CSV de OC, con revisión previa y consulta de disponibilidad. PDF e imágenes se leen con OpenAI. Consulta la [configuración de documentos](../../Integracion%20SIE/README.md).
- Despacho: cola, consulta por pedido, cruce OC vs guía con saldo, agenda, reprogramaciones (fecha original/vigente),
  lista de contingencia (Excel), indicadores de nivel de servicio.
- Abastecimiento: bajo stock, fecha límite de compra, reposición por proveedor, stock comprometido, artículo sin alterno,
  proveedor alterno, compras en tránsito, desempeño de proveedores, calidad de datos.
- Alertas con reglas fijas (sin IA), **una sola vez por cambio de nivel**; notificador WhatsApp (simulado / Twilio / Meta);
  programador diario.
- Orquestación: `POST /eventos` (entrada), `GET /eventos/salida` (salida), `GET /consulta_disponibilidad`, simulador de Ventas.
- **No incluido (etapa 7, al final):** tabla lista para copiar a SmartClic.

## Cómo correrlo
1. Instala Docker (o usa Codespaces).
2. Clona el repositorio.
3. `cp .env.example .env` y pon tu `OPENAI_API_KEY`.
4. Para generar y cargar datos sintéticos en Logística por separado, ejecuta `docker compose run --rm app python -m db.seed --ejemplo`.
5. `docker compose up --build`
6. En otra terminal, carga los datos: `docker compose run --rm app python -m db.seed --reset`
   (si falta `Supuestos_Abastecimiento_SEGCAL.xlsx`, el seed genera el mapa y el historial sintéticos)
7. Abre http://localhost:8000

Los datos de prueba son de **agosto/2026**: `FECHA_SIMULADA=2026-08-10` en `.env` fija el «hoy» de la demo. Déjalo vacío
para usar la fecha real.

Sin Docker: instala el lector de Integracion SIE según la guía compartida, ejecuta `pip install -r requirements.txt` y configura una PostgreSQL propia en `DATABASE_URL`, y
`uvicorn backend.main:app --reload`.

## Pruebas
`python -m pytest -q tests` (reglas de negocio; no requieren base de datos ni OpenAI).

## Estructura
```
frontend/   chat HTML (index.html, app.js, styles.css)
backend/    FastAPI: main, chat_openai, herramientas, reglas, alertas, whatsapp, programador, documentos, eventos, excel, prompts/
db/         schema.sql, seed.py, ejemplo.py
datos_prueba/  datos locales y ejemplos generados (excluidos por .gitignore)
```

## Seguridad
La clave de OpenAI vive solo en `.env` (excluido de Git). No subas OC/guías originales con RUC o cuentas.
Usa documentos sintéticos o autorizados.

## Pendientes del grupo (ver documento de diseño, sección 12)
Umbrales de alerta (`DIAS_AVISO`), horas de inventario desactualizado, modo y número de WhatsApp, formato final de eventos
con Ventas, indicador original/vigente, repositorio público o privado, plan de OpenAI, mapa producto→proveedor sintético.
