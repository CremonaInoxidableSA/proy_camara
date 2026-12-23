# Guía de diagnóstico · experiencia generalizada
| Síntoma | Comprobación y respuesta |
|---|---|
| La vista web funciona, el LCD sigue vacío | Distinguir captura, compositor y LCD. Identificar dueño de superficie, resolución, formato, stride y teclado. No detener Setup ni CODESYS. |
| La aplicación sólo funciona por SSH | Comparar usuario, directorio, permisos, variables, arquitectura, intérprete y bibliotecas. No trasladar un entorno virtual Windows a ARM. |
| Arranque bloqueado sin cámara | Iniciar interfaz antes de adquirir. Aislar captura, limitar esperas y reintentar. Vigilar latido del proceso por separado. Invalidar cuadros vencidos. |
| El maestro rechaza conexiones | Serializar solicitudes, reutilizar sesión, limitar pendientes. Tras error cerrar la conexión y volver a identificar antes de decodificar. |
| HTTP 200 y dato inválido | Verificar código IoT, CID, identidad, calidad y edad. Probar CID corto correlacionado. No atribuir al firmware el límite observado sólo en un simulador. |
| Sensor sustituido | Comparar Vendor ID, Device ID, variante, serie e IODD. Hasta confirmar mapa, conservar PDI hexadecimal sin unidades. No escribir ISDU o PDO. |
| Salto de presión o temperatura | Probar orden de bytes, signo, escala, offset, centinelas y límites. Ningún dato ausente equivale a cero. |
| Video atrasado o CPU saturada | Procesar el último cuadro, acotar colas y resolución, medir latencia y frecuencia. No confundir enlace TCP con recepción de imágenes. |
| Runtime y datos sobreviven al reinicio | Documentar sólo ese resultado. Un corte eléctrico es otra prueba. Vigilar almacenamiento, usar retención acotada y ensayar recuperación. |
| Diferencias entre releases | Comparar manifiestos y cambios propios en una copia. Actualizar primero en PC. Conservar la última versión recuperable. |

## Ejercicios reproducibles
- Ejecutar python -B 04_IFM_CORE/industry.py. La muestra 00FA vale 25 sólo con el mapa ficticio indicado. Probar una trama truncada y un centinela.
- El ejemplo J1939 separa PGN de dirección de destino en PDU1. No transmite CAN. Solicitar DBC autorizado para SPN y escalas.
- Observar los tests de histéresis, almacenamiento SQLite acotado y maestro simulado. Cambiar la identidad ficticia y comprobar que se detiene la lectura.
- Pedile a Codex «Agregá una variable simulada, probá sus límites y documentá el cambio sin acceder a hardware».
