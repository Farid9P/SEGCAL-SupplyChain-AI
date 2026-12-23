# SEGCAL | Supply Chain AI

Prototipo académico de Sistemas Integrados Empresariales (GE703, UNI, Grupo 3). Cuatro agentes conectados por un orquestador para recorrer la cadena de suministro de una comercializadora de equipos de protección personal.

## Qué puedes explorar

- **Comercial**: cotizaciones, validación de OC, promesa de entrega, seguimiento y escalamiento.
- **Logística**: disponibilidad, abastecimiento, despacho, guías y confirmación de entrega.
- **Finanzas**: verificación documental, facturación de prueba, cobranza y conciliación.
- **Mantenimiento**: disponibilidad de vehículos, averías y coordinación con Logística.
- **Orquestador SIE**: trazabilidad entre pedido, cotización, guía y factura.

Los asistentes de IA son opcionales. Las reglas deterministas y la confirmación humana gobiernan las operaciones. Todos los casos de la demostración usan datos de prueba; se trata de una arquitectura propuesta, no de una integración implementada en SEGCAL.

## Ejecutar la demo final

Requiere Git y Docker Desktop actualizado con contenedores Linux. En PowerShell:

```powershell
git clone https://github.com/Farid9P/SEGCAL-SupplyChain-AI.git
Set-Location SEGCAL-SupplyChain-AI
.\Iniciar_demo.cmd
```

El [panel integrado](http://127.0.0.1:15029/) se abre en el navegador. El script crea `PC4/Demo/.env` desde la plantilla si todavía no existe. Los casos funcionan sin clave de IA; si deseas probar el chat o la lectura de documentos, configura tu propia `OPENAI_API_KEY` en ese archivo local. El [seguimiento](http://127.0.0.1:15029/seguimiento) muestra el estado de los expedientes.

Usa `Detener_demo.cmd` para detener los servicios y conservar los datos. Si quieres repetir con una base vacía, usa `Reiniciar demo (estado inicial).cmd`, que solicita confirmación antes de eliminar los datos de la instancia.

## Casos de demostración

1. **Flujo normal.** Una OC coincide con la cotización vigente, se verifica el despacho y Finanzas registra la conformidad y factura de prueba.
2. **Excepción.** Una OC utiliza un precio anterior; Comercial registra la diferencia y escalamiento, y reanuda el flujo con la OC corregida.
3. **Contingencia logística.** Una avería cambia la disponibilidad de la flota y puede obligar a reprogramar una entrega.

Consulta las [instrucciones detalladas de la demostración](PC4/Demo/README.md).

## Componentes

| Componente | Código |
| --- | --- |
| Comercial | [Agente Comercial](Agente%20Comercial/AgenteComercial) |
| Logística | [Agente de logística](Agente%20de%20logistica/AgenteLogistica-main) |
| Finanzas | [Agente de Finanzas](Agente%20de%20Finanzas) |
| Mantenimiento | [Mantenimiento](Mantenimiento) |
| Orquestación | [Orquestador SIE](Orquestador%20SIE) |
| Contratos | [Integración SIE](Integracion%20SIE) |
| Panel y Docker Compose | [PC4/Demo](PC4/Demo) |

El inventario de la versión pública deriva del stock sintético de demostración. Los proveedores del historial simulado se identifican mediante seudónimos de prueba. No se incluyen archivos de configuración local ni credenciales personales.
