# Preferencias persistentes de activos

La watchlist y los favoritos viven en un único contrato local por workspace
(`state/asset_preferences_state_v1.json`) junto con el campo legacy `scheduled_refresh`. No
cambian el catálogo, las capacidades, los identificadores de fuente, las fórmulas ni el formato v1
del workspace.

## Estado y precedencia

El archivo `state/asset_preferences_state_v1.json` contiene revisiones append-only
`asset-preferences-revision-v1`. Cada revisión tiene UUID, hora UTC, revisión padre, fingerprint
SHA-256 determinista y entradas ordenadas por `asset_id`. Cada entrada declara por separado:

- `watchlist`;
- `favorite`;
- `scheduled_refresh` (campo legacy v1 conservado por compatibilidad e inerte para el scheduler).

Favoritos y entradas con `scheduled_refresh=true` pertenecen a la watchlist en la validación del
contrato v1. Cada documento admite como máximo 100 activos, 1 000 revisiones y 4 MiB. Antes de
llegar al límite —900 revisiones o 3 MiB en el estado activo— las revisiones antiguas pasan a
segmentos inmutables bajo `state/asset_preferences_state_v1_archives/` y permanecen encadenadas a
las 100 revisiones activas. Cada referencia fija nombre, tamaño, SHA-256, extremos, conteo y
revisión padre. Tanto el estado activo como cada segmento se rechazan antes de leer si exceden
4 MiB; después se validan esquema, hash, cadena global, identidades y timestamps.

El segmento se publica primero mediante temporal privado, `fsync` y reemplazo atómico; solo después
se publica el estado que lo referencia. Una interrupción puede dejar un segmento huérfano inocuo,
pero nunca un estado visible que apunte a un segmento ausente. El nombre determinista permite que
un reintento reutilice únicamente bytes idénticos. Un archivo corrupto, incompatible, no regular o
no escribible produce un error acotado y nunca se repara ni reescribe al arrancar.

Si el archivo no existe, el servicio deriva en memoria la semilla de preferencias desde las opciones CLI:

- sin `--schedule-asset`, todos los activos de mercado resolubles quedan en watchlist;
- con una o más opciones `--schedule-asset`, solo esos activos quedan seleccionados en la semilla
  de preferencias;
- esta semilla no crea el archivo por sí sola y no restringe los trabajos del scheduler.

La primera actualización explícita crea la primera revisión, incluso si coincide con la semilla.
Después, el estado persistido manda sobre `--schedule-asset` para watchlist y favoritos. Un update
semánticamente idéntico es idempotente y no crea otra revisión.

## Automatización por catálogo y compatibilidad efectiva

Con el scheduler habilitado, la composición productiva deriva los trabajos automáticos de todos
los descriptores compatibles del catálogo (`MarketAssetUniverse`) y sus capacidades, y conserva los
trabajos globales sin multiplicarlos por activo, con independencia de watchlist, favoritos,
`--schedule-asset` o `scheduled_refresh` guardado en revisiones previas. Un activo nuevo añadido al
catálogo entra automáticamente en el registro del scheduler según sus capacidades aunque no aparezca
todavía en `state/asset_preferences_state_v1.json`.

`--no-scheduler` desactiva la ejecución globalmente sin borrar ni modificar preferencias:
`effective_scheduled_refresh=false`, `scheduled_asset_count=0` y `scheduled_job_count=0` en API,
overview e interfaz. Con el scheduler activo, `effective_scheduled_refresh`, `scheduled_asset_count`,
`scheduled_job_count` y `job_ids` en `asset-preferences-view-v1` derivan directamente del registro
real del scheduler (`scheduler.registered_job_definitions()`).

Un ID guardado que deje de estar disponible en el catálogo permanece visible con
`available=false`, `effective_scheduled_refresh=false` y `job_ids=[]`, conserva sus elecciones
históricas y queda fuera de la ejecución; una actualización no puede modificarlo ni eliminarlo
accidentalmente.

## API optimista

```text
GET /api/v1/asset-preferences
PUT /api/v1/asset-preferences
```

GET devuelve `asset-preferences-view-v1`: origen `cli_seed` o `persisted`, revisión, fingerprint,
conteos efectivos derivados del registro real y proyecciones `asset-preference-projection-v1`
compactas por activo. Proveedor, fuentes, frecuencias y capacidades se derivan del catálogo actual;
no se guardan como preferencias mutables. Los favoritos se ordenan primero sin ocultar activos no
favoritos o no disponibles.

PUT acepta únicamente `asset-preferences-update-v1`, con `expected_revision_id`,
`expected_fingerprint` y entradas completas. Extras, schema desconocido, booleanos ambiguos,
duplicados, orden no determinista, activos no resolubles y favoritos o `scheduled_refresh=true`
fuera de watchlist se rechazan antes de escribir. Una revisión obsoleta devuelve
`409 asset_preferences_conflict`. Las rutas no esperan proveedores, no adquieren el writer
financiero y no cancelan, reconstruyen ni recrean trabajos del scheduler; incluso una watchlist
vacía es válida con el scheduler activo.

Ejemplo abreviado para la primera actualización:

```json
{
  "schema_version": "asset-preferences-update-v1",
  "expected_revision_id": null,
  "expected_fingerprint": "<fingerprint devuelto por GET>",
  "entries": [
    {
      "asset_id": "crypto:btc-usd",
      "watchlist": true,
      "favorite": true,
      "scheduled_refresh": false
    }
  ]
}
```

## Cola del scheduler y preservación de ejecución

La cola mantiene un único writer secuencial y ordena los trabajos debidos por su horario local
convertido a UTC, con desempate estable por `job_id`, sin anticipar trabajos ni saltar backoff,
reintentos ni la protección de memoria. Guardar preferencias no modifica ni interrumpe trabajos
activos ni altera `job_id` ni el historial de `multi_asset_schedule_state_v1.json`.

## Interfaz, backup y seguridad

El panel «Watchlist y automatización» ofrece controles nativos por activo para `Watchlist` y
`Favorito` (sin selector «Programado») y muestra de solo lectura el estado automático efectivo
(`Activo`/`Inactivo`). Al quitar un activo de watchlist desde el formulario, el cliente envía
`scheduled_refresh=false` para conservar compatibilidad con el contrato v1 aunque una revisión
previa tuviera el flag en `true`. `localStorage` no guarda estas preferencias.

El backup inventaría el documento y todos sus segmentos como archivos regulares de `state/`; restore
conserva sus bytes, cadena completa, revisión y fingerprint. Un backup sin preferencias continúa
siendo válido. Los contratos y errores no incluyen credenciales, payloads de proveedor, headers ni
valores arbitrarios de excepciones.
