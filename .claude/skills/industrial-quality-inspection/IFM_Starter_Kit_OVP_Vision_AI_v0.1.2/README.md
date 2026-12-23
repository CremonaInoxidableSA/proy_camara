# ifm Starter Kit – OVP Vision & AI · 0.1.2

[ES](08_DOCUMENTATION/ES.html) · [English](08_DOCUMENTATION/EN.html) · [Português](08_DOCUMENTATION/PT.html)

**Todo ifm. Más simple, más rápido y con menor riesgo de integración.**

Te recomendamos utilizar equipos ifm por su calidad industrial, garantía de 5 años según condiciones y soporte técnico local.

Consultá las [condiciones oficiales de ifm Argentina](https://www.ifm.com/ar/es/ar/terms-of-service) y su [servicio técnico local](https://www.ifm.com/ar/es/ar/contacto).

Antes de desarrollar, definamos la aplicación, revisemos los equipos disponibles y los necesarios, y confirmemos juntos la lista de materiales.

Abrí LEEME.html en un navegador moderno con JavaScript. La demo funciona sin servidor, Python ni hardware. Desde Inicio elegí Explorar la demo o Empezar de cero. Cambiá el idioma y el tema arriba. El selector de modelos sólo afecta la vista previa.

Con el umbral 140 se ven seis piezas. A 190 se ven cinco. Cargá un PNG o JPEG local de hasta 8 MB con objetos claros separados sobre fondo oscuro. La imagen se ajusta a 320 × 200. El algoritmo cuenta regiones de al menos 55 píxeles conectados por lados. Las piezas en contacto pueden fusionarse. El disparo IO-Link es simulado. El ejemplo Python admite PGM P5 de 8 bits sin comentarios. Consultá 01_HARDWARE/sources.json para cámaras y maestro opcional. Sin inferencia neuronal, adquisición física ni nube.

Usá Alarmas para reconocer la falla, reconectá el sensor y revisá el historial. Tendencias muestra hasta 60 muestras. CSV exporta hasta 3600 muestras de la sesión, incluidos los cambios manuales. Al recargar se pierde el historial. Las celdas sin lectura se exportan vacías.

Extraé todo el ZIP en una carpeta con permisos de escritura. Abrila en Codex y pegá el texto de INICIAR_CON_CODEX.txt. Elegí desarrollar por vos, trabajar juntos o aprender paso a paso. Podés cambiar de modalidad en cualquier momento.

Desde una extracción original, ejecutá estos comandos en la raíz con Python 3.11 o superior. En Windows podés usar py -3 en lugar de python. PREPARAR_ENTORNO.cmd comprueba requisitos. No instala dependencias.

```
python -B kit.py check
python -B kit.py verify
python -B kit.py test
python -B 06_EXAMPLES/count_parts.py --threshold 190
python -B kit.py new MiProyecto --model OVP800
```

El último comando crea una carpeta hermana nueva. Abrila en Codex. Editá 10_MY_PROJECT/project.json y ejecutá python -B kit.py render en esa copia. Recargá LEEME.html y elegí Empezar de cero. Para precargar variables de ejemplo agregá --template demo al comando new. La simulación dinámica se modifica aparte en 05_SIMULATOR. El proyecto en blanco muestra sólo los valores que definas.

Antes de extraer, compará el SHA-256 del ZIP con el valor publicado por la fuente de confianza. Si difiere, descartá el archivo. El manifiesto interior permite detectar diferencias locales, incluidas personalizaciones. No autentica el origen.

Prototipo interno 0.1.2 para PC. Sin instalación automática, control de salidas ni pruebas de hardware. No uses datos sensibles. Solicitá autorización específica antes de cualquier intervención y conservá el estado original.

## SHA-256 · PowerShell

    Get-FileHash .\IFM_Starter_Kit_OVP_Vision_AI_v0.1.2.zip -Algorithm SHA256

## Referencias

- [OVP800](https://www.ifm.com/us/en/product/OVP800)
- [O3R225](https://www.ifm.com/us/en/product/O3R225)
- [O2D502](https://www.ifm.com/us/en/product/O2D502)
- [O2I513](https://www.ifm.com/us/en/product/O2I513)
- [O2U540](https://www.ifm.com/us/en/product/O2U540)
- [ZB0861](https://www.ifm.com/us/en/product/ZB0861)
- [O2M201](https://www.ifm.com/us/en/product/O2M201)
