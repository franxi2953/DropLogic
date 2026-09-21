# Vision Y Correccion

Los helpers de vision son opcionales. Solo funcionan cuando el sistema tiene los modulos necesarios de camara, microscopio y/o XY stage.

Los flujos con Simulator y DMLite pueden usar modos debug y utilidades de correccion logica.

## Verificar Gotas

`verify_droplets()` comprueba presencia de gotas con microscopio/YOLO. Al omitir `frame_idx`, usa el último frame realmente aplicado y sus gotas activas, no el final planificado ni el cursor del siguiente frame. Pausa la ejecución antes de llamarla.

```python
results, frame_files = system.advanced_drop.verify_droplets(
    droplet_ids=[1, 2],
    save_frames_path="runs/verification_frames",
)
```

Sin un plan ejecutado, indica la esquina superior izquierda esperada `[fila, columna]` de una gota registrada:

```python
results, frame_files = system.advanced_drop.verify_droplets(
    expected_positions={1: [34, 42]},
    save_frames_path="runs/verification_frames",
)
```

La forma de la gota debe estar registrada para centrar el microscopio; esta llamada no crea líquido ni cambia posiciones lógicas. Omite `droplet_ids` para inspeccionar todos los objetivos resueltos o indica un subconjunto. No combines `expected_positions` con `frame_idx`. Un `frame_idx` explícito se refiere al último plan aplicado: rechaza frames futuros/no aplicados y comprueba líquido actual en coordenadas históricas; no recupera imágenes antiguas.

La herramienta MCP acepta los mismos argumentos (claves JSON como `"1"`) y devuelve `validation_results`, `frame_files`, `stage_movements`, el `frame_idx` resuelto, `position_source`, `expected_positions` y `simulated`. En MCP las rutas relativas se resuelven bajo el directorio gestionado de capturas; Python directo usa la ruta proporcionada.

El método Python devuelve:

- `results`: diccionario de `droplet_id` a `True` o `False`.
- `frame_files`: rutas de imagen guardadas cuando se pasa `save_frames_path`.

Requisitos:

- modulo XY stage
- modulo de camara o microscopio
- `DropletPositionValidator` inicializado
- streamer del microscopio operativo y modelo YOLO de gotas cargado para comprobaciones reales

La verificación mueve el stage y cambia temporalmente iluminación e imagen. Guarda evidencias: un `False` sin imagen utilizable es inconcluso, no demuestra que falte líquido. Se comprueba presencia cerca del centro esperado, no identidad de la gota. Inspecciona cualquier discrepancia antes de corregir posiciones lógicas o borrar nada.

Usa debug mode para probar recuperacion sin vision hardware:

```python
results, frame_files = ad.verify_droplets(
    expected_positions={1: [34, 42]},
    debug=True,
    save_frames_path="runs/debug_verification",
)
```

`debug=True` devuelve booleanos simulados e imágenes negras opcionales; no ejecuta YOLO. Registra primero la forma de la gota 1; este ejemplo no necesita un plan ejecutado.

## Corregir Posicion Logica

Usa `correct_droplet_position()` cuando la gota fisica esta en un electrodo distinto al que cree el planner.

```python
ad.correct_droplet_position(
    droplet_id=1,
    correct_pos=(34, 42),
)
```

Esto anade un frame de correccion, actualiza la trayectoria y actualiza la esquina actual de la gota.

Haz esto en vez de asignar `droplet.origin_corner = ...` desde un script de protocolo.

## Mover Stage Al Centro De La Gota

```python
ok = ad.move_to_droplet_center(
    droplet_id=1,
    wait_before_check=0.5,
    wait_after_check=0.5,
)
```

Calcula el centro de la gota, lo convierte a coordenadas de stage, actualiza `xy_stage.position` y espera a que termine el movimiento.

Devuelve `True` si tiene exito y `False` si falta la gota, hay timeout o falla el comando de stage.

## Detectar Condensados

`detect_condensates()` ejecuta deteccion de gotas y condensados sobre un frame proporcionado o sobre frames capturados por el microscopio.

```python
results, annotated = ad.detect_condensates(
    confidence_threshold=0.25,
    crop_droplet=True,
    crop_padding=50,
    return_annotated=True,
    save_image_path="runs/condensates.png",
)
```

Devuelve:

- `results`: diccionario indexado por coordenadas normalizadas del centro de la gota.
- `annotated`: imagen anotada cuando `return_annotated=True`.

Debug mode crea detecciones mock:

```python
results, annotated = ad.detect_condensates(
    debug=True,
    return_annotated=True,
)
```

## Ajustes De Captura

Cuando `frame=None`, `detect_condensates()` captura frames de fluorescencia y brightfield usando la ruta de camara/microscopio del sistema, y despues intenta restaurar los ajustes previos.

Opciones principales:

- `fluo_exposure`
- `fluo_light`
- `brightfield_exposure`
- `brightfield_light`

Usa frames explicitos si quieres control total:

```python
frame = system.visualizers.streamer.get_raw_frame()
results, annotated = ad.detect_condensates(frame=frame, return_annotated=True)
```
