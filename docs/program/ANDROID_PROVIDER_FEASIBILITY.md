# Puerta de viabilidad: proveedor de IA nube en Android sin PC

**Estado: viable bajo condiciones; smoke test real pendiente de aprobación humana.** Este informe separa lo que valida el contrato offline de lo que necesita un dispositivo, una cuenta y autorización de gasto. La implementación de `hefesto/core_contracts.py` es lógica local pura: no inicia conexiones ni solicita credenciales.

## Decisión y alcance

Prometeo puede ofrecer un modo autónomo de nube en Android solo cuando hay conectividad, el proveedor está listo y el usuario configuró una vía de autenticación oficial que admita ese tipo de cliente. El contrato `contracts/v0.1.0/provider_contract.json` distingue ese modo de **Potenciado**, que requiere un PC autorizado y conectado, y de **Sin IA por falta de conexión**. La mera presencia de internet o una sesión de suscripción en otra aplicación no demuestra que exista acceso API.

La puerta se cierra si no se verifican compatibilidad del proveedor, autenticación oficial, almacenamiento seguro, presupuesto y límites de cuenta. El contrato prohíbe extraer cookies, copiar tokens de terceros, suplantar clientes y eludir facturación. Las llamadas de API facturables están desactivadas por defecto; para permitir una llamada deben existir habilitación explícita, autorización humana, límite mensual en céntimos y saldo calculado dentro del límite.

## Matriz de viabilidad

| Área | Evaluación | Evidencia y condición de aceptación |
|---|---|---|
| CPU y ABI | Viable en ARM64 para el cliente HTTP/API oficial y la lógica Kotlin | No se propone ejecutar un modelo grande local. El rendimiento real depende del dispositivo, radio y proveedor; falta medir el APK en el hardware objetivo. |
| Sandbox Android | Viable con permisos mínimos de red y almacenamiento privado de la aplicación | Cada app opera bajo su identidad y sandbox. No se depende de leer los datos privados de otra app ni de automatizar su sesión. La compilación y revisión del manifiesto pertenecen al smoke test de Prometeo. |
| Credencial Android | Condicionada a Android Keystore | El contrato permite la clave API Android solo con `android_keystore`; nunca `SharedPreferences` ni texto plano. El programa maestro registra Android Keystore con AES-GCM como probado en Prometeo. Esta tarea no vuelve a ejecutar ni inspeccionar esa prueba, así que la considera evidencia heredada, no una prueba reproducida aquí. |
| Suscripción de consumo | No es una credencial API portable | Una suscripción de la aplicación de consumo autoriza el uso dentro de sus superficies y condiciones. No autoriza extraer cookies o tokens, imitar su cliente, ni reutilizar su sesión desde otra app. OpenAI describe facturación separada para ChatGPT y API; cualquier crédito promocional elegible es un beneficio API separado que debe activarse y respetar sus condiciones. |
| SDK/API oficial | Viable si el proveedor ofrece acceso y el usuario habilita la cuenta correspondiente | La API puede tener claves, cuotas, tarifas, límites y condiciones propias. Por ejemplo, OpenAI separa los sistemas de facturación de ChatGPT y API; Gemini API documenta configuración de facturación de Cloud para su nivel de pago. Revisar precios y términos vigentes del proveedor antes de cada smoke test. |
| OAuth | Condicionado a soporte oficial para cliente Android | No se presume que OAuth exista para todos los proveedores ni que un flujo de aplicación web pueda reutilizarse. La matriz de autenticación exige confirmar soporte oficial y almacenar la credencial conforme a la plataforma. |
| Hefesto Connect | Alternativa cuando hay un PC voluntariamente conectado | El modo **Potenciado** declara que requiere PC. Comparte únicamente el cooldown de cuenta previsto por contrato, nunca tokens entre nodos. No cuenta como autonomía sin PC. |

## Elección de implementación

Se elige **Kotlin nativo + contratos JSON versionados y vectores golden**. El contrato es pequeño, inspeccionable y compartible entre Hefesto y Prometeo; permite probar la misma política en Python y Kotlin sin incluir un intérprete Python en el APK. Evita trasladar al teléfono dependencias, runtime y superficie de empaquetado de Chaquopy para un conjunto de decisiones que no requiere Python. Termux tampoco es una base de producto: exige una instalación y un entorno externos al sandbox normal de la app, no representa el comportamiento de una aplicación Android nativa y no resuelve la autorización del proveedor.

La paridad se define por versión fijada, esquema exacto y vectores reproducibles, no por asumir que dos implementaciones “parecen equivalentes”. Core, Connect y App aceptan únicamente los pins declarados en la matriz `exact_pin`. Las pruebas offline aquí ejecutadas son `python -m unittest tests.test_provider_contract` (32 pruebas): incluyen validación de contratos y vectores, denegación por defecto, presupuesto, backoff, reinicio de sesión y redacción. No prueban conectividad Android, compatibilidad comercial de una cuenta ni autonomía de extremo a extremo.

## Puerta temprana

La puerta pasa a **offline/mock** cuando el contrato y todos los vectores golden pasan en ambos runtimes, el APK compila para ARM64, los secretos no aparecen en logs/evidencias y las llamadas de pago permanecen desactivadas. Pasa a **emulador** cuando se comprueban sandbox, estados sin red/con red, reinicio y almacenamiento Keystore sin contactar un endpoint facturable. Solo pasa a **smoke test real** cuando una persona autoriza proveedor, cuenta, dispositivo, endpoint, duración y límite máximo de gasto. Un resultado mock o de emulador nunca se presenta como prueba de autonomía real.

## Protocolo de smoke test real (requiere aprobación humana)

1. Registrar proveedor, método oficial habilitado, modelo/endpoint y condiciones de uso vigentes. Confirmar que la cuenta tiene acceso API y revisar su tarifa y cuota; una suscripción de consumo por sí sola no basta.
2. La persona responsable fija un máximo en céntimos, periodo, número máximo de solicitudes y criterio de parada. No se ejecuta si el límite falta, es cero o no está autorizado explícitamente.
3. Instalar una compilación identificada en un dispositivo ARM64 de prueba. Crear/usar una credencial de prueba de privilegio mínimo; guardarla en Android Keystore y no incluirla en código, argumentos, fixtures, capturas o logs.
4. Con el teléfono sin conexión, verificar que se informa **Sin IA por falta de conexión** y no se intenta una llamada. Con red y sin proveedor/autorización listos, verificar cierre seguro. No usar herramientas de inspección de tráfico para extraer secretos de otras apps.
5. Antes de cada solicitud, comprobar el presupuesto restante y aplicar límites del proveedor, `Retry-After` y cooldown cooperativo. Enviar una única solicitud inocua, de coste estimado conocido, al endpoint oficial. Detenerse ante coste desconocido, autenticación inesperada, respuesta de facturación, fuga de datos o discrepancia de saldo.
6. Confirmar el consumo en el panel oficial de la cuenta y compararlo con el registro local. Revocar la credencial de prueba al terminar, comprobar que el reinicio de sesión conserva ledger y cooldown, y guardar evidencia redactada sin cuerpos sensibles ni credenciales.

Hasta esa aprobación y ejecución, el estado de conectividad real, gasto, latencia y autonomía permanece **pendiente**. No se han activado llamadas pagas para esta tarea.

## Fuentes oficiales consultadas

- OpenAI Help Center, [Managing billing for ChatGPT and the API platform](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform): sistemas y cargos separados; acceso API requiere configuración de facturación propia.
- OpenAI Help Center, [API credits benefit for eligible ChatGPT subscriptions](https://help.openai.com/en/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions): el crédito elegible se reclama para una organización API y sigue las condiciones y límites de API.
- Google, [Gemini API: Get started](https://ai.google.dev/gemini-api/docs/get-started): creación de clave y configuración de facturación para elevar el nivel de servicio.
- Google, [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing): tarifas y modelo de cobro API; consultar de nuevo antes de cualquier prueba real porque pueden cambiar.

La matriz describe el diseño y las restricciones verificadas en el contrato, más las condiciones publicadas en las fuentes enlazadas. No constituye asesoramiento legal ni una afirmación de que una suscripción concreta permita usar APIs; mandan los términos del proveedor aplicables a la cuenta y al cliente.
