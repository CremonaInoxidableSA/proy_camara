# ifm Starter Kit – AL159x Node-RED · 0.1.2

[ES](08_DOCUMENTATION/ES.html) · [English](08_DOCUMENTATION/EN.html) · [Português](08_DOCUMENTATION/PT.html)

**Todo ifm. Más simple, más rápido y con menor riesgo de integración.**

Te recomendamos utilizar equipos ifm por su calidad industrial, garantía de 5 años según condiciones y soporte técnico local.

Consultá las [condiciones oficiales de ifm Argentina](https://www.ifm.com/ar/es/ar/terms-of-service) y su [servicio técnico local](https://www.ifm.com/ar/es/ar/contacto).

Antes de desarrollar, definamos la aplicación, revisemos los equipos disponibles y los necesarios, y confirmemos juntos la lista de materiales.

Abrí LEEME.html en un navegador moderno con JavaScript. La demo funciona sin servidor, Python ni hardware. Desde Inicio elegí Explorar la demo o Empezar de cero. Cambiá el idioma y el tema arriba. El selector de modelos sólo afecta la vista previa.

P1 a P4 simulan señales y P5 a P8 están libres. El panel HTML y el flujo son ejemplos independientes. En una instancia local de Node-RED aislada en 127.0.0.1, importá 06_EXAMPLES/flow.json una sola vez. Revisá y desplegá sólo en PC. Pulsá normal, alarm y offline y comprobá en Debug los estados OK, HIGH y COMM. El endpoint GET /ifm-kit-sim/v1?scenario=offline devuelve P1 nulo. La pestaña vacía está en 10_MY_PROJECT/blank-flow.json. No importar en el maestro.

Usá Alarmas para reconocer la falla, reconectá el sensor y revisá el historial. Tendencias muestra hasta 60 muestras. CSV exporta hasta 3600 muestras de la sesión, incluidos los cambios manuales. Al recargar se pierde el historial. Las celdas sin lectura se exportan vacías.

Extraé todo el ZIP en una carpeta con permisos de escritura. Abrila en Codex y pegá el texto de INICIAR_CON_CODEX.txt. Elegí desarrollar por vos, trabajar juntos o aprender paso a paso. Podés cambiar de modalidad en cualquier momento.

Desde una extracción original, ejecutá estos comandos en la raíz con Python 3.11 o superior. En Windows podés usar py -3 en lugar de python. PREPARAR_ENTORNO.cmd comprueba requisitos. No instala dependencias.

```
python -B kit.py check
python -B kit.py verify
python -B kit.py test
node 06_EXAMPLES/test_flow.js
python -B kit.py new MiProyecto --model AL1591
```

El último comando crea una carpeta hermana nueva. Abrila en Codex. Editá 10_MY_PROJECT/project.json y ejecutá python -B kit.py render en esa copia. Recargá LEEME.html y elegí Empezar de cero. Para precargar variables de ejemplo agregá --template demo al comando new. La simulación dinámica se modifica aparte en 05_SIMULATOR. El proyecto en blanco muestra sólo los valores que definas.

Antes de extraer, compará el SHA-256 del ZIP con el valor publicado por la fuente de confianza. Si difiere, descartá el archivo. El manifiesto interior permite detectar diferencias locales, incluidas personalizaciones. No autentica el origen.

Prototipo interno 0.1.2 para PC. Sin instalación automática, control de salidas ni pruebas de hardware. No uses datos sensibles. Solicitá autorización específica antes de cualquier intervención y conservá el estado original.

## SHA-256 · PowerShell

    Get-FileHash .\IFM_Starter_Kit_AL159x_NodeRED_v0.1.2.zip -Algorithm SHA256

## Referencias

- [AL1590](https://www.ifm.com/us/en/product/AL1590)
- [AL1591](https://www.ifm.com/us/en/product/AL1591)
- [Node-RED](https://nodered.org/docs/)
