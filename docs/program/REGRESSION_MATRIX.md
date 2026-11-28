# Matriz de regresión Hefesto + Prometeo

**Fuente:** categorías de la Sección 9 del paquete auditado de TASK-7301.  
**Criterio:** toda capacidad nueva debe conservar la suite previa de Hefesto y
añadir cobertura determinista a la suite del área afectada. Las pruebas de
hardware real se limitan a laboratorio propio y las acciones críticas requieren
autorización expresa.

## Categorías obligatorias

| # | Categoría de la Sección 9 | Cobertura de regresión y suites Hefesto |
|---|---|---|
| 1 | PC solo: suite previa y nuevas capacidades verificadas | Ejecutar las suites previas de CLI, estado, ciclo de tareas, seguridad, trust, aprobación, evidencias, Telegram y Hermes; añadir tests unitarios y de integración del cambio de PC. |
| 2 | Móvil solo: proveedor nube real y acciones básicas sin ordenador; reconexión; denegación de permiso; recuperación de estado | Tests de contratos y lógica offline; pruebas Android instrumentadas para proveedor oficialmente disponible, acciones básicas, reconexión, permiso denegado y recuperación tras proceso reiniciado. |
| 3 | Cooperación: descubrimiento de nodo autorizado, delegación de tarea pesada de laboratorio, retorno de resultado verificado, cancelación | Tests de protocolo y contratos Connect para descubrimiento autorizado, lease/delegación, validación de resultado y cancelación idempotente; integración PC–Android en red de laboratorio. |
| 4 | Independientes: trabajos separados a la vez, sin mezcla de memoria ni estado; gestionar límites de cuenta | Tests de aislamiento concurrente de proyectos/sesiones, namespaces de memoria y estado, y límites de cuenta/proveedor. |
| 5 | Desconexión: pérdida de red antes/durante/después de un trabajo, lease expirado, duplicado, resultado tardío, reinicio de ambos nodos; sin repetir efectos | Tests deterministas con reloj y transporte simulado: desconexión en cada etapa, expiración, duplicados, resultados tardíos y reinicio; verificar idempotencia y ausencia de efectos repetidos. |
| 6 | Seguridad: nodo desconocido no ejecuta nada, certificado revocado, scopes insuficientes, archivo hostil aislado, intentos de prompt injection, segregación profesional | Suites de seguridad de Hefesto y tests Connect para identidad, mTLS, revocación y scopes; tests de sandbox/archivos hostiles, prompt injection y aislamiento profesional. Ningún nodo sin confianza puede ejecutar. |
| 7 | Dispositivos: emulador y al menos un BLE/IoT de laboratorio propio; simulación de radio Android; ninguna actualización real crítica sin autorización y compatibilidad | Tests con emulador y fixtures de radio; integración con dispositivo BLE/IoT propio de laboratorio; probar guardas de compatibilidad y aprobación antes de cualquier actualización crítica. |
| 8 | UX: accesibilidad, claro/oscuro, permisos, estado visible, batería/temperatura, cancelación | Tests de interfaz e instrumentación para accesibilidad, temas, permisos, estados, indicadores de batería/temperatura y cancelación; comprobar foco, etiquetas y estados de error. |
| 9 | Distribución: APK instalable y firmada mediante proceso controlado, documentación, migración reversible y matriz de compatibilidad Core/Connect/App | Pipeline reproducible de build y firma controlada; instalación de APK; tests de migración hacia delante/atrás con fixtures; documentación y matriz de compatibilidad versionada para Core, Connect y App. |

## Mapa de suites existentes

| Área | Suites/capacidades Hefesto que deben permanecer verdes | Ampliación esperada |
|---|---|---|
| Núcleo y CLI | `tests/test_cli.py`, suites de configuración, comandos y compatibilidad | Contratos Core versionados, checksums y vectores golden compartidos con Prometeo. |
| Orquestación | Suites de tareas, resume, delegación, revisión, verify y done | Trabajos distribuidos, leases, cancelación, concurrencia e idempotencia. |
| Seguridad | Suites de `trust`, approvals, guard, sandbox y validación de rutas | Identidad Connect, mTLS, revocación, scopes, archivos hostiles y segregación. |
| Evidencias | `tests/test_evidence.py` y verificación de cadena | Resultados remotos firmados/verificables, procedencia y recuperación ante desconexión. |
| Integraciones | Suites de Telegram, Hermes y adaptadores de proveedores | Proveedor Android oficial, políticas de coste y reconexión sin credenciales compartidas. |
| Android/Prometeo | Contratos JSON, pruebas Kotlin unitarias e instrumentadas | Room, Keystore, Compose, permisos, dispositivos, accesibilidad y distribución. |

Los nombres de suites son un mapa por dominio; la selección exacta de módulos
se fija con cada tarea de implementación. El verify determinista y la revisión
independiente de Hefesto son gates complementarios de la regresión.
