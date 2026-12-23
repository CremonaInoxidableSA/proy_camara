---
name: industrial-signals-integration
description: Integración de señales y equipos de planta — maestros IO-Link y pasarelas de sensores, sensores de presencia/fotocélulas usados como disparo, switches y red industrial, PLC, buses (CAN/J1939), Node-RED y paneles HMI. Usar al leer o decodificar datos de proceso de sensores, construir adaptadores de solo lectura, alarmas con histéresis, almacenamiento de muestras, flujos de Node-RED con escenarios simulados, al conectar el resultado de inspección con la línea (rechazo, disparo) o al diagnosticar lecturas inválidas.
---

# Integración de señales industriales

Guía genérica (independiente del fabricante) derivada de un kit de arranque de maestros de señales con
Node-RED. Complementa a `vision-system-integration` y `industrial-quality-inspection`.
En este proyecto todavía no hay equipos de este tipo conectados: todo se desarrolla y prueba en simulación.

## 1. Antes de desarrollar

- Definir aplicación y objetivo; relevar lo existente: versión de Node-RED y flujos actuales, modelo del
  maestro, puertos usados y libres, dispositivos conectados, archivos de descripción de cada dispositivo
  (variante exacta) y señales necesarias.
- Lista de materiales confirmada antes de programar (ver `vision-system-integration` §1). Valores
  desconocidos: `null` con motivo y próxima acción.
- Trabajar en una instancia local aislada (p. ej. Node-RED escuchando sólo en 127.0.0.1). Nunca importar
  ni desplegar flujos de prueba en el equipo de campo sin autorización.

## 2. Adaptador de solo lectura (patrón obligatorio)

- **Lista blanca finita de lecturas**: identidad del equipo (código de producto, serie, MAC) y, por puerto,
  modo, estado, nombre, serie, vendor ID, device ID y bytes de datos de proceso. Cualquier otra ruta
  (escritura, reinicio, firmware, escritura acíclica) se rechaza **antes** de enviar nada.
- **Verificación de identidad antes de leer**: comparar modelo, serie y MAC con el equipo registrado; si no
  coinciden, detener la lectura de sensores. Una IP es sólo una dirección.
- **Correlación de transacciones**: cada solicitud lleva un identificador (CID) que se incrementa y da la
  vuelta dentro de su rango; la respuesta debe traer el mismo CID y código de éxito. HTTP 200 no alcanza.
- Serializar solicitudes, reutilizar la sesión, limitar pendientes; ante error cerrar la conexión y volver
  a identificar antes de decodificar. Limitar tamaño de respuesta y tiempo de espera.
- Configuración incompleta (IP, modelo, serie, MAC, ruta de MAC validada, cantidad de puertos) → rechazar.
- HTTP sin cifrar y sin autenticación sólo en red aislada, autorizada y para pruebas controladas.

## 3. Datos de proceso

- Hasta confirmar el mapa del dispositivo, conservar los bytes en **hexadecimal crudo sin unidades**
  (calidad "bytes reales; mapa pendiente"). No inventar unidades ni escalas.
- Decodificar sólo con el mapa del dispositivo: offset, tamaño, orden de bytes, signo, escala, offset
  aditivo y valores centinela (inválido/fuera de rango → `None`). Validar longitud: trama truncada → error.
- Ningún dato ausente equivale a cero. Puerto sin sensor operativo → valores `None`, nunca el nombre
  del sensor anterior.
- Sensor sustituido: comparar vendor ID, device ID, variante, serie y archivo de descripción antes de reutilizar el mapa.
- CAN/J1939: separar PGN de la dirección de destino (formato PDU1 cuando el PF < 240); pedir el archivo de
  definición autorizado para SPN y escalas. No transmitir.

## 4. Alarmas, almacenamiento e historial

- Alarmas con **histéresis** (umbral alto y umbral de liberación, bajo < alto); valor ausente o no finito →
  estado `BAD`, distinto de `OK`. Estado de comunicación separado (`COMM`).
- Almacenamiento acotado (SQLite con retención por cantidad o tiempo); cada muestra con UTC, etiqueta,
  valor y calidad (`SIM`, `RAW`, `BAD`...). Exportación CSV con celdas vacías para lecturas ausentes.
- Alarmas reconocibles por el operador e historial de reconexiones.

## 5. Node-RED

- Flujos importables con un solo nodo de simulación que genere los escenarios `normal`, `alarm` y
  `offline` (en `offline` el valor es nulo y la alarma es `COMM`), más un endpoint HTTP de prueba con el
  escenario como parámetro (400 si es inválido).
- Un nodo de validación antes de cualquier decodificador: código de estado, CID esperado, código de
  respuesta y presencia del valor; si algo falla, `{quality: "BAD", value: null}`.
- Test automático del flujo: todos los cables apuntan a nodos existentes; el código del nodo coincide con
  su archivo fuente; los tres escenarios producen la alarma esperada.

## 6. Conexión con la inspección visual

- **Disparo**: una fotocélula o sensor de presencia (directo o vía maestro) indica "producto en posición";
  el sistema de visión captura o elige los cuadros de ese instante. Hasta tener el sensor, el disparo es
  por software (seguimiento) y se documenta como tal.
- **Rechazo**: la salida hacia un expulsor o PLC es una **escritura**: requiere autorización explícita,
  responsable designado, prueba en seco y procedimiento seguro. Mientras tanto el resultado se publica
  sólo como dato (API, registro), sin accionar salidas.
- Contador del sistema contra contador independiente de la línea para medir exactitud de conteo.

## 7. Diagnóstico

| Síntoma | Respuesta |
|---|---|
| El maestro rechaza conexiones | Serializar, reutilizar sesión, limitar pendientes; tras error cerrar y re-identificar. |
| HTTP 200 pero dato inválido | Verificar código de respuesta, CID, identidad, calidad y antigüedad del dato. No atribuir al firmware un límite visto sólo en un simulador. |
| Saltos en presión o temperatura | Revisar orden de bytes, signo, escala, offset, centinelas y límites. |
| Sensor reemplazado | Comparar identificadores y variante antes de aplicar el mapa; mientras tanto, hexadecimal crudo. |

## 8. Límites

Sin autorización no conectarse a equipos, no desplegar, no escribir parámetros, datos de proceso de salida,
firmware, red, PLC ni salidas. No enviar registros a terceros ni guardar secretos. Puesta en marcha y
recuperación: ver `vision-system-integration` §8.
