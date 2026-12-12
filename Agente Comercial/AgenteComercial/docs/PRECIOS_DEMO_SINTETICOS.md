# Precios sintéticos del catálogo de demostración

**Solo para pruebas locales. No son precios ni costos confirmados de SEGCAL.** El modo demo mantiene los 26 costos sintéticos que ya existían y añade las 166 variantes del maestro de productos. Para los faltantes, se tomó un precio publicado de un producto comparable como base de referencia y se aplicó 15 %: `precio_demo = referencia_web × 1.15`, redondeado a céntimos. La base de referencia se guarda separada en `data/precios_estimados_referencia.csv`; el costo real queda vacío. El catálogo completo queda en `data/catalogo_demo_completo.csv`.

## Comprobación de la regla del 15 %

Los 26 precios existentes salen exactamente de `costo × 1.15` mediante `precio_de_lista()`; por tanto, se mantuvo la misma regla para los faltantes. Comparación orientativa de algunos precios sintéticos actuales con ofertas publicadas:

| Producto comparable | Precio demo actual | Referencia web observada | Lectura |
|---|---:|---:|---|
| Guante nitrilo 18 pulgadas | S/ 19.55 | S/ 21.50–28.00 | El demo es algo menor; varían marca, unidad e IGV. |
| Casco seguridad blanco | S/ 28.52 | S/ 56.00 para casco 3M | No es equivalente directo de marca/modelo. |
| Bota de PVC blanca | S/ 43.70 | S/ 57.75 para bota PVC con acero | Referencia comparable; varían modelo y certificación. |
| Lente claro básico | S/ 2.99 | S/ 4.90 para lente Nitro | Aproximación de producto básico. |
| Mandil PVC | S/ 20.93 | S/ 20–35 | Está dentro del rango publicado. |
| Overol descartable | S/ 7.48 | S/ 8.90–15.00 | Algo menor que la referencia observada. |

Las descripciones y especificaciones no siempre coinciden; algunas tiendas publican precios con IGV y otras no indican si la unidad es pieza o par. Por eso las comparaciones no validan precios comerciales ni permiten inferir el costo de SEGCAL. La columna `criterio` del CSV de referencias identifica la clase de comparable usada para cada SKU.

## Fuentes consultadas el 7 de diciembre de 2026

- [Guante nitrilo 18 pulgadas, S/ 21.50](https://safetysolutions.pe/tienda/equipos-de-proteccion-personal/guantes-de-seguridad/guante-nitrilo-mapa-verde-18-con-flocado-tallas-8-9-y-10/); [otras ofertas 18 pulgadas](https://prosein.pe/producto/guante-nitrilo-18-solvex/).
- [Bota PVC con punta de acero, S/ 57.75](https://www.treck.pe/calzado-de-seguridad/botas-pvc).
- [Casco 3M de seguridad, S/ 56](https://herculesgroup.pe/categoria-producto/equipos-de-seguridad/cascos-de-seguridad/).
- [Mandil PVC, S/ 20–25](https://force.pe/cp/epp/proteccion-corporal/mandiles-industriales/).
- [Lentes de seguridad, precios publicados](https://epp21.com/lentes-de-proteccion-personal/).
- [Overoles y ropa laboral, precios publicados](https://epp21.com/productos/ropa-de-trabajo/).
- [Cartucho 3M 6003, S/ 53.10 + IGV](https://www.gpnsac.com/producto/cartucho-6003-3m/); [filtros respiratorios P100, referencias por par](https://epp21.com/filtros-para-respirador/).
- [Guantes industriales de malla de acero, S/ 306.80 + IGV](https://www.gpnsac.com/producto/guante-anticorte-en-malla-metalica-steelpro/).
- [Termómetro digital de alimentos, S/ 20](https://jpsystems.pe/product/termometro-digital-cocina-liquidos-solidos-alimentos/); [catálogo de termómetros y temporizadores](https://altacocina.com.pe/wp-content/uploads/2026/09/TERMOMETROS-Y-TEMPORIZADORES-CATALOGO-ALTA-COCINA-2026.pdf).

El modo demo usa estos valores únicamente para recorrer cotizaciones y pedidos de prueba. Para precios reales se requiere la lista vigente de SEGCAL y validación de una persona autorizada.
