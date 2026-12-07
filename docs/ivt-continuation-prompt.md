# Prompt de continuación: ensamblaje IVT desde el estado heredado

Hereda el estado vivo y el historial del run anterior. Lee primero `CURRENT_STATE`, el objetivo inicial y los resultados de las herramientas; no reinicies el sistema, no limpies la matriz, no borres gotas y no recrees productos ya existentes. Comprueba qué reservorios y gotas siguen presentes, qué ejecuciones están realmente aplicadas, qué gotas están verificadas y qué volumen medido tiene cada una. Si hay una ejecución activa, espera a su resultado antes de planificar.

Carga las guías pertinentes mediante `NEXT_GUIDES` en el razonamiento de cada fase. Para extracción usa 07 y 08; para movimiento usa 06 y 14; para medición usa 04 y 10; para split/merge usa 13. Sigue la regla crítica para cada condición: si una contribución de un reactivo equivale a siete gotas, extráela y muévela como una única gota compacta de siete electrodos, no como siete gotas individuales. Las huellas estrechas son frágiles: `1x1`, `1x2`, `1x3` y cualquier forma `1xN` o `Nx1` tiene solamente una fila o una columna; úsalas solo cuando el protocolo lo exija y muévelas en tramos cortos con checkpoints. Minimiza el número de gotas independientes creadas desde cada reserva y la distancia total recorrida. No uses `split_mode="linear"` para fabricar siete gotas de C. Usa `split_mode="1to2"` con un `split_size` compacto de siete electrodos (topología aproximadamente 2x4, con una celda omitida) y deja la contribución cerca de su siguiente pareja de mezcla.

Trabaja una condición completa cada vez. Para cada operación: planifica, inspecciona `ok`, `planning_success`, `primitive_validation`, colisiones y frames; ejecuta un segmento acotado con `execute_segment_to_breakpoint`; espera la evidencia terminal; verifica las gotas extraídas o mezcladas antes de continuar. No cuentes una gota por el resultado del plan: solo por evidencia física positiva.

Para medir un volumen, llama a `measure_droplet_volumes(..., verify_voltage=true, gap_height_microns=50)`. Esa opción debe aplicar `VerifyVoltage` durante la captura Brightfield y restaurar `RunVoltage` antes de devolver el resultado. Comprueba en el resultado `voltage_guard.action`, `voltage_guard.restored_preset`, la imagen anotada, la calibración y el volumen nL. No supongas que un electrodo equivale a otro: usa los volúmenes medidos para calcular las proporciones y documenta cualquier desviación.

Para la condición baseline, realiza esta secuencia:

1. Extrae desde C una sola gota compacta de siete electrodos. Ejecútala, verifícala y mide su volumen con `verify_voltage=true`.
2. Muévela mediante tramos cardinales cortos hasta una posición de preparación delante de T, sin alejarla innecesariamente.
3. Extrae desde T una sola gota con el volumen necesario para la contribución T. Ejecútala, verifícala y mide su volumen con `verify_voltage=true`.
4. Mueve T junto a la gota de C y planifica/ejecuta el merge. Verifica la mezcla y conserva su identidad y volumen estimado.
5. Mueve la mezcla delante de W. Extrae desde W una sola gota compacta de dos electrodos, ejecuta, verifica y mide su volumen con `verify_voltage=true`.
6. Haz merge de W con la mezcla. Verifica el producto final, llévalo a una posición central cercana y segura para incubación y divídelo en dos gotas mediante la geometría de split validada. Ejecuta y verifica las dos gotas finales.

Repite la misma lógica para las cuatro condiciones del objetivo inicial, usando estas contribuciones por condición y manteniendo una sola gota por contribución de cada reservorio:

| Condición | C | T | S | W |
|---|---:|---:|---:|---:|
| baseline | 7 electrodos en una gota | 1 gota | 0 | 2 electrodos en una gota |
| salt | 7 electrodos en una gota | 1 gota | 1 gota | 1 gota |
| template | 7 electrodos en una gota | 2 gotas o una contribución T equivalente, según el volumen medido | 0 | 1 gota |
| both | 7 electrodos en una gota | 2 gotas o una contribución T equivalente, según el volumen medido | 1 gota | 0 |

Si T requiere dos adiciones independientes por su volumen o por la geometría, mantén esas dos gotas juntas y cercanas; no conviertas C en siete gotas. Después de cada merge, vuelve a verificar antes de mover. Mantén las ocho gotas finales separadas, identificadas por condición y con volumen/posición/evidencia registrados. No inicies la incubación ni las capturas térmicas hasta que las ocho estén físicamente verificadas; después sigue el protocolo de temperatura y adquisición del objetivo inicial.

Si una extracción, merge, split, medición o verificación falla, conserva la gota y el reservorio, inspecciona la evidencia, recupera con tramos cortos y replanifica. Nunca fuerces aceptación de una gota no detectada ni sustituyas una contribución agrupada por una hilera de gotas pequeñas solo para hacer encajar el plan.
