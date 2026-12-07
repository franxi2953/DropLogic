# Configuracion

`config.json` es el archivo de configuracion por defecto que usan los sistemas de DropLogic.

El default publico vive en la raiz del repositorio:

```text
config.json
```

Si instancias un sistema sin pasar una ruta alternativa, el sistema carga configuracion estable desde `config.json` en el directorio actual de ejecucion. Si lanzas los ejemplos desde la raiz del repositorio clonado, ese archivo es el default del repositorio:

```python
from droplogic.hardware.DMLite import DMLite

system = DMLite(config_file="config.json")
```

Si tu script corre desde otra carpeta, pasa una ruta explicita. Puedes conservar el default del repositorio y usar una copia especifica de tu maquina:

```python
system = DMLite(config_file="local_config.json")
```

`local_config*.json`, `config.local.json` y `calibration_data.json` estan ignorados por Git para que la calibracion privada de una maquina se quede local.

El estado runtime se guarda aparte. La matriz activa de electrodos se persiste en un sidecar local junto al config, por ejemplo `config.runtime-state.json`, y se restaura en la siguiente inicializacion del hardware. Pasar `reset_matrix=true` arranca con la matriz apagada y reemplaza la matriz persistida por ceros cuando el reset se procesa. Otros valores vivos como lecturas de temperatura, posicion de platina, luces, camara y microscopio no se restauran desde el sidecar.

`DMLite` y `BOXMini` son plataformas hardware de [Acxel](https://www.acxel.com/). Este repositorio contiene adaptadores Python y logica de control compartida alrededor de hardware compatible; el hardware del proveedor y los archivos nativos de runtime no forman parte de la libreria.

Los valores publicos `front_panel.bitmap_dll_path` y `front_panel.asset_library_path` son `null`. Configura las rutas del runtime y de la biblioteca de animaciones instalados por separado en `local_config.json`, o usa `DROPLOGIC_EQ2008_DLL` y `DROPLOGIC_FRONT_PANEL_ASSET_LIBRARY`. La configuracion publica no depende de una carpeta local de pruebas del SDK.

## Se Sube Al Repositorio?

Si. El `config.json` base forma parte del repositorio publico porque define el esquema por defecto y sirve como punto de partida.

No pongas secretos, rutas privadas de SDK, librerias nativas, API keys ni credenciales personales dentro de este archivo. Los SDKs de proveedores y assets nativos de runtime quedan excluidos del repositorio.

## Que Necesita DMLite

`DMLite` solo necesita el bloque `electrode_matrix`.

Campos obligatorios:

| Campo | Significado | Default |
| --- | --- | --- |
| `electrode_matrix.rows` | Numero de filas de la matriz | `128` |
| `electrode_matrix.columns` | Numero de columnas de la matriz | `128` |
| `electrode_matrix.voltage` | Voltaje de actuacion | `55` |
| `electrode_matrix.version` | Implementacion de bajo nivel | `DMLite` |
| `electrode_matrix.matrix` | Matriz fallback estatica/esquema default | `[]` |

Para el setup actual de DMLite, los defaults del repositorio son adecuados. Normalmente no hay que editar `electrode_matrix.matrix` a mano; la ultima matriz runtime activa se restaura desde el sidecar local, o se usan ceros si no existe un sidecar/default valido.

`electrode_matrix.version: "DMLite"` carga el runtime nativo correspondiente al sistema operativo y arquitectura de CPU actual. Los runtimes DMLite soportados son Windows x86_64, macOS Apple Silicon, Linux x86_64, Raspberry Pi OS 64-bit y Raspberry Pi OS 32-bit. Si el archivo de runtime correspondiente no esta instalado, `DMLite()` lanza un error claro.

## Que Necesita El Simulator

`Simulator` usa:

| Campo | Significado |
| --- | --- |
| `electrode_matrix.rows` / `columns` | Tamano de la matriz simulada |
| `electrode_matrix.voltage` | Valor de voltaje simulado |
| `xy_stage.position` | Posicion inicial de la platina mock |

El resto del archivo puede quedarse con valores por defecto para flujos solo de simulacion.

## Que Necesitan Sistemas Tipo BOXMini

Los sistemas de hardware mas grandes usan mas bloques:

| Bloque | Para Que Se Usa | El Usuario Suele Editar |
| --- | --- | --- |
| `temperature` | Modulo serie de temperatura | `Port`, `version` |
| `xy_stage` | Posicion, parametros de movimiento y limites | `safe_limits`, `position`, `motion_params` |
| `camera_settings` | Exposicion/ganancia de camara MVS | `auto_exposure`, `exposure_time`, `gain`, `version` |
| `microscope_settings` | Exposicion/canal/serie del microscopio | `Port`, `current_channel`, `total_channels` |
| `light_settings` | Controladores de luz ring/coaxial | `VID`, `PID`, `upled_serial`, intensidades, `version` |
| `capacitive_feedback` | Seleccion del modulo de feedback | `version` |

Solo rellena estos bloques si el sistema que instancias realmente crea esos modulos.

## Bloque De Calibracion

`calibration` contiene los valores medidos que se usan en runtime para conversion de pixeles de camara, conversion electrodo/platina y compensacion opcional de backlash XY.

Calibracion de pixeles actual:

| Campo | Valor | Significado |
| --- | --- | --- |
| `calibration.pixel_calibration.AM16k.microns_per_pixel` | `0.51413882` | um por pixel |
| `calibration.pixel_calibration.AM16k.pixels_per_micron` | `1.94500000` | pixeles por um |

Mapeo platina/electrodo:

| Campo | Significado |
| --- | --- |
| `calibration.chip_origin` | Coordenada de platina correspondiente al electrodo `(0, 0)` |
| `calibration.electrode_mapping.inter_row` | Delta de platina al avanzar una fila de electrodo |
| `calibration.electrode_mapping.inter_column` | Delta de platina al avanzar una columna de electrodo |
| `calibration.electrode_mapping.offset_x` / `offset_y` | Offsets extra aplicados antes de convertir |
| `calibration.backlash_steps` | Compensacion opcional de backlash XY por direccion |

Mide y actualiza `chip_origin`, `inter_row` e `inter_column` para cada maquina fisica y alineacion de chip.

## Flujo Practico De Edicion

1. Empieza desde el `config.json` del repositorio.
2. Copialo a `local_config.json` para cambios especificos de tu maquina.
3. Actualiza solo los bloques que usa el sistema que vas a instanciar.
4. Ejecuta una prueba sencilla con Simulator o DMLite.
5. Commitea solo cambios de esquema/default, no calibraciones locales privadas.
