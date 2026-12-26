# Auditoría base de Hefesto 3.0 y Prometeo 1.0

**Fecha de corte:** 2026-11-28  
**Referencia de código:** `main` en `150a3376865b2696a63babf2d4602fc327d643e3`  
**Etiqueta:** `v2.7-stable-pre-3.0`

## Estado auditado

La base de partida es Hefesto `v2.7-stable-pre-3.0`. El commit completo es
`150a3376865b2696a63babf2d4602fc327d643e3`; la referencia corta `150a337686`
coincide con `HEAD`, con la rama `main` y con la etiqueta indicada.

La instancia ejecutora estable está instalada por separado en
`C:\Users\usuario\hefesto`. La instancia se conserva como orquestador estable.
El trabajo de Hefesto 3.0 se desarrolla en ramas y worktrees de desarrollo;
no se actualiza la copia ejecutora en caliente.

## Evidencias y tareas

El estado base registra **245 tareas completadas**. La verificación local de la
cadena de evidencias terminó con `Cadena de evidencias íntegra (245 evidencias)`;
el directorio `.hefesto/evidence` contiene 245 ficheros `TASK-*.json`.

## Entorno y servicios

El inventario auditado del entorno de desarrollo registra Python 3.13, Java 21,
Android SDK con API 31–36 y AVDs. En esta sesión se midieron Python 3.13.2 y
Java 21 (build 21+35-LTS-2513). `adb` y `emulator` no están disponibles por PATH
en este checkout; no se infiere de ello que el inventario auditado del equipo
sea distinto.

Los proveedores de agentes se usan en modo de suscripción. Esta base no autoriza
activar APIs de pago ni presupuestos de consumo.

El repositorio privado `MGarcia3849/Prometeo` fue creado y su visibilidad privada
se confirmó mediante los metadatos de GitHub. No se accedió ni se publicaron
credenciales.

## Límites de esta auditoría

Esta auditoría documenta las comprobaciones identificadas arriba y los datos
auditados suministrados para el corte. No afirma que un AVD se haya arrancado
en esta sesión ni que se haya compilado una APK. Las evaluaciones de candidatos
de terceros deben referenciar el commit o la fecha de consulta, sus metadatos y
el fichero de licencia comprobado.
