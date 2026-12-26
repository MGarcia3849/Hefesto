# Decisiones de arquitectura: programa Hefesto 3.0 + Prometeo 1.0

Fecha de corte: 2026-11-28. Las decisiones preservan la base `v2.7-stable-pre-3.0`
y los contratos existentes de Hefesto.

## ADR-01 — Core portable, contratos SemVer y Android nativo

**Estado:** Aceptada.

**Contexto.** Hefesto y Prometeo requieren intercambiar contratos estables sin
acoplar la aplicación Android al código Python ni a una rama flotante.

**Decisión.** Extraer incrementalmente interfaces puras a `hefesto/core/` y
publicar contratos JSON versionados con SemVer y checksums SHA-256 bajo
`contracts/v0.1.0/`. Prometeo será una aplicación Kotlin nativa con Jetpack
Compose, Room y Android Keystore. Cada versión de la app fija una versión
concreta del bundle de contratos; no depende de `main` flotante ni requiere
Termux.

**Alternativas evaluadas.** Chaquopy no forma parte del núcleo MVP: añade carga
y complejidad ARM64/NKD que no se justifican mientras los contratos JSON y la
lógica Kotlin nativa permitan verificar paridad mediante esquemas y vectores
golden.

**Consecuencias.** Cada cambio incompatible requiere una versión mayor del
contrato. La CI valida esquemas, checksums y vectores compartidos antes de
publicar un bundle.

## ADR-02 — Automodificación segura e instancia estable

**Estado:** Aceptada.

**Contexto.** Hefesto desarrolla nuevas capacidades de orquestación y no debe
dejar su proceso ejecutor en un estado parcialmente actualizado.

**Decisión.** Fijar `v2.7-stable-pre-3.0` (`150a337686`) y mantener la copia
ejecutora `C:\Users\usuario\hefesto` separada y congelada como orquestador estable.
El desarrollo ocurre en ramas/worktrees aislados. La actualización de la copia
estable requiere revisión y autorización humana; no hay sobrescritura en caliente.

**Consecuencias.** Hefesto conserva sus gates de `review`, `done`, `finish`,
`trust`, aprobación y seguridad. La integración a la rama principal se realiza
mediante `hefesto finish` con confirmación humana.

## ADR-03 — Hefesto Connect opt-in

**Estado:** Aceptada.

**Contexto.** Prometeo necesita colaborar con un Hefesto de escritorio en la red
local sin abrir un canal remoto por defecto.

**Decisión.** Connect permanece desactivado por defecto y requiere activación
explícita. El descubrimiento usa mDNS/NSD, con dirección IP manual como opción.
El emparejamiento verifica QR/huella; el canal utiliza autenticación mutua
(mTLS), protección anti-replay y revocación de pares.

**Consecuencias.** La app funciona sin Connect. El descubrimiento no concede
confianza por sí solo y toda operación mantiene la política de aprobación de
Hefesto.

## ADR-04 — Puerta temprana de proveedor nube Android

**Estado:** Aceptada.

**Contexto.** Las suscripciones de consumo usadas por proveedores desde el PC no
equivalen a acceso Android mediante SDK o API oficial.

**Decisión.** Validar pronto la viabilidad del proveedor nube en Android sin PC,
primero con contratos offline y emulador. No se extraen cookies ni tokens de
aplicaciones de terceros y no se activa una API de pago sin autorización humana
y límite presupuestario explícito.

**Consecuencias.** La documentación distinguirá suscripción de consumo,
autenticación disponible oficialmente en Android y uso de SDK/API facturable.
La falta de un proveedor aprobado no bloquea las funciones offline.

## ADR-05 — Modo Profesional segregado y no intrusión en el proyecto piloto

**Estado:** Aceptada.

**Contexto.** Los flujos profesionales necesitan separación de datos y
credenciales respecto a la experiencia de consumo.

**Decisión.** El Modo Profesional mantiene almacenamiento y credenciales
segregados, sin salida a nube de consumo ni memoria compartida. El programa no
modifica ni inspecciona el proyecto piloto.

**Consecuencias.** La separación se verifica mediante pruebas de aislamiento y
controles de acceso. Toda integración futura con sistemas externos requiere
alcance y autorización propios.
