# Changelog

Todas las novedades notables de Hefesto se documentan en este archivo.

El formato se basa en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y este proyecto se adhiere a [Semantic Versioning](https://semver.org/lang/es/).

## v2.8.0 — 2026-12-26

Primera versión preparada para que la usen otras personas: licencia MIT, README con inicio rápido y la suite en verde también en Linux.

### Publicación
- Licencia MIT (`LICENSE`).
- README nuevo: qué es Hefesto, qué lo distingue e inicio rápido; las guías de complementos pasan al final.
- La documentación ya no lleva rutas ni nombres de proyectos personales.
- Las pruebas restauran el entorno con `addCleanup`: un `patch.dict` de una subclase dejaba el PATH sin `git` y, en Linux, fallaban 200 pruebas.

### Desde v2.5.0, en resumen
- Orquestador determinista en python (0 tokens) con pausas limpias por cuota, continuación tras `unblock` y fases en lenguaje natural.
- Telegram y Hermes: proyectos por nombre, aprobaciones y desbloqueos del propietario, usuarios y grupos, incidencias, envío de documentos, debate de expertos en solo lectura y despliegue seguro tras `finish`.
- Gate de movimiento más preciso (sin falsos positivos en Flutter, CSS ni 3D) y aprobación de animaciones sin gasto de tokens.
- Sincronización automática de ramas entre fases y git de solo lectura para Claude.
- Generación de apps, OSINT documental, evidencias técnicas y fábrica de herramientas con contratos, sandbox, SBOM y aprobación.

### Diagnóstico entre intentos (`[diagnose]`)
- Cuando un `verify` falla, unas reglas deterministas lo clasifican con evidencias (diff y ficheros cambiados, no solo el nombre de la excepción): entorno, transitorio, código o indeterminado.
- Entorno (falta un comando o una dependencia que el cambio no introdujo): no cuenta como intento; `done` y el loop paran con la evidencia.
- Transitorio (puerto ocupado, red, timeout): se repite el verify hasta `diagnose.infra_retries` veces sin gastar intento ni tokens.
- Código o indeterminado: un modelo ligero de `diagnose.use` devuelve CAUSA, EVIDENCIA, NO REPETIR y CORRECCIÓN, con salida y diff recortados (`max_summary_chars`, `max_diff_chars`). Va al principio de `last_error`, así el siguiente intento lo recibe. Un fallo idéntico reutiliza el diagnóstico sin llamar al modelo.
- En `done`, el diagnóstico con modelo se hace fuera del lock del proyecto. Su consumo aparece en `hefesto tokens` con el rol `diagnose`.

### Orquestador híbrido y contexto sin lecturas completas
- Con `orchestrator.default = "python"`, el loop cede al primer LLM de `orchestrator.use` solo las tareas de `orchestrator.llm_for_kinds` (por defecto `app`, `web`: design pass) y `llm_for_sizes` (`L`: hay que dividirlas). El resto lo coordina python sin gastar tokens.
- El paso `next` y AGENTS.md ya no obligan a leer DECISIONS.md y LEARNINGS.md enteros: el paquete trae las entradas relevantes.
- Una entrada de DECISIONS/LEARNINGS con `#siempre` en su título se incluye en el paquete de todas las tareas (decisiones obligatorias y restricciones de seguridad).
- Este proyecto pasa a `default = "python"` con `use = ["claude:sonnet", "codex", "gemini"]`; Opus queda para `plan`.

### Consumo de tokens (`hefesto tokens`)
- Nuevo comando `hefesto tokens` con informe por proveedor, modelo, rol y tarea, desperdicio y recomendaciones con ahorro estimado; salida en texto, `--json` y `--html`; `--apply`/`--revert` para las cadenas de roles recomendadas.
- El consumo del orquestador de `hefesto loop` se registra en `usage.jsonl` (antes no se medía).
- Claude registra la caché leída y escrita, los turnos y el coste que informa la CLI; Codex y Gemini separan la entrada en caché. `usage.jsonl` añade `task_id`, `attempt` y la posición en la cadena del rol.
- Nueva sección `[tokens]` con precios por modelo y umbrales de las recomendaciones.

### Gate de movimiento en tareas que no son de interfaz
- En tareas `backend`, `docs`, `infra` o `code`, y antes de `deploy`, el gate ya no analiza las salidas que git ignora (`dist/` regenerado por el verify) ni el código de servidor (`.ts`, `.py`, `.go`…) fuera de rutas de interfaz que solo menciona `.mp4` o transiciones de ffmpeg. Antes esas tareas quedaban bloqueadas sin poder aprobarse.
- Si una de esas tareas introduce movimiento en interfaz, el bloqueo indica que la tarea debe declararse `kind: app` o `kind: web`, y busca aprobaciones de esos tipos.
- Las tareas `app`/`web` y la etapa `deploy` no cambian: las salidas ignoradas se siguen revisando en todas las etapas con la exención por baseline.

### Replica funcional
- Documenta el inventario observable, la matriz de funcionalidades, las propuestas de mejora y los comandos `replica study`, `features`, `approve`, `plan` y `check`, con sus límites legales y técnicos.

### Hermes Agent

### Hermes Agent
- Integra Hermes como motor subordinado de Hefesto y documenta la instalación estable en Windows, los perfiles y el flujo de aprobación.
- Documenta el arranque automático del bot de Hefesto al iniciar sesión en Windows.

### Telegram
- Añade la guía de configuración, allowlist, comandos, aprobaciones, PIN, operación y recuperación del gateway de Telegram.
- Mantiene un único bot de Hefesto y documenta las operaciones directas y las que requieren aprobación.
- Actualiza la guía para conversar en lenguaje natural, aprobar o cancelar con botones o respuestas breves, introducir el PIN por mensaje y reiniciar el gateway sin duplicarlo; aclara la identidad de Hefesto y los perfiles Hermes de solo lectura.
- Añade el piloto automático con narración, respuesta inmediata y autocorrección, además de roles de propietario, colaborador e informador y el flujo de incidencias con capturas y aprobación privada (fases 44 y 45).

### Fase 30 — Especificación de tareas
- Añade campos opcionales `scope`, `out_of_scope`, `risks` y `requires_approval` al ROADMAP y al paquete; `hefesto doctor` comprueba la coherencia de instrucciones entre CLIs.

### Fase 31 — Benchmark interno
- Añade `hefesto bench`, un benchmark offline con 12 escenarios y proveedores falsos, informes JSON y comparación entre ejecuciones.

### Fase 32 — Fiabilidad del harness
- Clasifica errores de delegación, hace explícito el presupuesto de reintentos transitorios y permite reanudar operaciones interrumpidas sin repetir efectos completados.

### Fase 33 — Auditoría predespliegue
- Añade una revisión local de costes, accesibilidad, acceso a datos, comunicaciones y abuso, integrada en `deploy` mediante `security.predeploy`.
- Registra el informe y sus límites; los indicios requieren revisión y no equivalen a una certificación normativa.

## v2.5.0 — 2026-11-19

### Add-on v2.5

- Documenta `approval`, `replica`, `security` y `visual-experience`, sus comandos reales, límites, pruebas y recuperación manual.
- `hefesto migrate` añade por defecto `visual.motion = static` y los perfiles de seguridad ausentes; preserva los valores existentes y crea primero una copia en `.hefesto/backups/`.
- Los flujos mantienen sus confirmaciones humanas; Hefesto no hace push, merge ni despliegue automáticos.

### Fase 22 — Tablero animado de la forja

- Añade `hefesto dashboard` para consultar el progreso y la actividad real de delegaciones; `hefesto dashboard --once` imprime una instantánea estática.
- Registra inicio y fin de cada delegación con proveedor, modelo, CLI, rol, proceso y resultado, con textos redactados.

### Odysseus

- Documenta la investigación externa opcional por API HTTP, el token de entorno, los límites y el tratamiento de los informes como datos no fiables.
- Explica cómo configurar `adapters.local` con el servidor de modelos de Odysseus u Ollama y habilitar `last_resort` para continuar localmente cuando no haya cuota.
- Aclara que Hefesto no instala Odysseus ni incluye su código AGPL-3.0.

### Bóveda Obsidian

- **Documentación de la bóveda (`TASK-1706`, `README.md`):** Explica la exportación unidireccional de solo lectura, cómo abrir en Obsidian `.hefesto/vault/` y `~/hefesto/memory/`, generar el Canvas del ROADMAP, revisar candidatas mediante `revision` con TTY y confirmación humana, y usar la CLI de Obsidian opcional.

### Fase 21 — Guías web actuales

- Añade `hefesto web-guidance search|retrieve|legacy-scan` para Modern Web Guidance 1.0.0 preinstalado, con telemetría desactivada, validación de rutas, salida acotada y redactada. La ausencia del binario no afecta al resto de Hefesto.
- Registra la skill fijada para tareas web. No se duplica ECC ni Playwright: sus funciones ya están cubiertas por el orquestador y las skills existentes.

### Fase 20 — Entrega autónoma por proyecto

- Documenta autorizaciones humanas persistentes de una sola vez para PR y despliegue.
- Describe el destino explícito por proyecto en `.hefesto/deploy.toml`, el PR idempotente y el despliegue desde el worktree verificado, sin prometer detección automática del hosting.
- Explica pausas por destino ausente o ambiguo, recuperación de interrupciones y límites de reintentos.
- Añade comprobación de guía y smoke offline con CLIs falsas, sin llamadas comerciales ni consumo de cuota.

### Diseño y verificación visual

- **Contratos de diseño y verificación visual (`TASK-1601`, `tests/test_visual.py`):** Contratos para el contexto `DESIGN.md`/`PRODUCT.md`, las referencias de diseño, las capturas con `playwright-cli`, `impeccable detect`, el flujo `design pass` y la evidencia visual que recibe el revisor.
- **`DESIGN.md` y `PRODUCT.md` como contexto fijo (`TASK-1602`, `hefesto/packet.py`, `hefesto/project.py`, `hefesto/distribution.py`):** Los documentos existentes se incluyen en los paquetes de tareas visuales `app`/`web` para los roles visual y reviewer dentro del presupuesto. Sin un `PRODUCT.md` sustantivo, solo el Core propone `impeccable init` con el humano; en proyectos existentes se puede delegar `impeccable document` para crear `DESIGN.md`, sin sobrescribir documentos. `adopt` añade las rutas locales de impeccable a `.gitignore`.
- **Referencias de diseño desde awesome-design-md (`TASK-1603`, `hefesto/visual.py`, `hefesto/cli.py`):** `hefesto design ref <sitio>` descarga el `DESIGN.md` fijado de VoltAgent/awesome-design-md a `.hefesto/design/refs/<sitio>.md` como inspiración, sin alterar el documento del proyecto; `--list` muestra los sitios disponibles y se validan los nombres de sitio.
- **Capturas como evidencia visual (`TASK-1604`, `hefesto/visual.py`, `hefesto/config.py`, `hefesto/acceptance.py`):** La sección opcional `[visual]` configura rutas, viewports, URL base y comando de arranque. Al aceptar tareas `app`/`web`, `playwright-cli` captura cada ruta y tamaño, y la sonda comprueba scroll horizontal, contenido recortado y solapamientos; las capturas e informe quedan en la evidencia. Si la CLI no está instalada, avisa y omite las capturas sin bloquear.
- **`impeccable detect` como verify determinista (`TASK-1605`, `hefesto/visual.py`, `hefesto/acceptance.py`):** Con `[visual] detect = true`, ejecuta la versión fijada de impeccable sobre los ficheros de interfaz, con telemetría desactivada, guarda el informe y aplica `detect_fail_on`. Respeta las excepciones del proyecto; los cambios de excepciones hechos por trabajadores delegados fallan el verify y solo el Core puede añadirlas con motivo. Sin el binario o con una versión distinta, avisa y omite el detector; la evidencia aclara que no comprueba que la página funcione.
- **Flujo orquestado de diagnóstico, comandos y pulido (`TASK-1606`, `hefesto/visual.py`, `hefesto/cli.py`, `prompts/protocol/next.md`):** `hefesto design pass TASK` y `next` para tareas `app`/`web` ejecutan `critique` (UX) o `audit` (técnico), guardan el informe y delegan cada comando sugerido por separado con checkpoint; `polish` siempre va al final. `bolder`/`overdrive` requieren diagnóstico previo, `animate` va después de los comandos y antes de `polish`, y `craft` no se usa. Incluye los atajos `critique → bolder → polish`, `audit → harden → optimize` y `typeset → layout → polish`.
- **Evidencia visual disponible para el revisor (`TASK-1607`, `hefesto/packet.py`, `hefesto/visual.py`, `hefesto/router.py`, adaptadores):** El paquete de revisión de tareas visuales incluye el informe del detector y las rutas de capturas; los adaptadores que admiten imágenes las adjuntan, los demás reciben el texto y se respeta el máximo `[visual] max_images`.
- **Documentación de diseño y verificación visual (`TASK-1608`, `README.md`):** Documentación del contexto `DESIGN.md`/`PRODUCT.md`, `design ref`, `[visual]`, las capturas `playwright-cli`, el verify `impeccable detect` y el flujo `design pass`.

### Catálogo de skills

- **Contratos del catálogo de skills (`TASK-1501`, `tests/test_skill_catalog.py`):** Suite de contratos para el campo `kind` de las tareas del ROADMAP, la carga y validación de `catalog/skills.toml` (sin propiedad exclusiva de proveedor y con commits fijados), la selección determinista por rol, modo, `kind` y preferencia de proveedor, la sincronización segura con `hefesto skill sync` y el escaneo opcional con fallo cerrado de AgentShield.
- **Campo `kind` en las tareas del ROADMAP (`TASK-1502`, `hefesto/roadmap.py`):** Soporte y validación del campo opcional `kind` (`app`, `web`, `backend`, `docs`, `infra`) en `Task.kind`, con deducción determinista desde `files` (`roadmap.infer_kind`) por mayoría y orden de desempate (`app > web > backend > infra > docs`; sin ficheros → `backend`).
- **Catálogo único de skills y herramientas sin dueño (`TASK-1503`, `catalog/skills.toml`, `hefesto/skill_catalog.py`):** Catálogo `catalog/skills.toml` y validador `skill_catalog.load()` con licencias permisivas permitidas (`ALLOWED_LICENSES`), commits SHA-1 de 40 hex obligatorios en skills, binarios en tools (sin `npx`), `roles`, `modes` por rol, `kinds`, puertas `interactive` y preferencia no exclusiva `providers`; incluye `impeccable` (flujo v4 sin `craft`), `web-design-guidelines`, `playwright-cli`, las seis skills de `Leonxlnx/taste-skill`, las ocho de `affaan-m/ECC` y `agentshield`.
- **Selección por rol, modo, tipo y proveedor (`TASK-1504`, `hefesto/skill_select.py`, `hefesto/packet.py`, `hefesto/cli.py`):** Función `skill_select.from_catalog` que filtra las entradas del catálogo por rol de la delegación y `kind` de la tarea, prioriza sin exclusividad por proveedor, reserva los modos `interactive` al rol `core`, excluye de todo paquete las entradas y modos de `verify`, inyecta en el paquete los modos asignados (`modos: …`) y el aviso `modos prohibidos para este rol (exigen un humano o son de verify): X — no los ejecutes` cuando la skill está instalada o el rol la recibe entera, y muestra la explicación por rol en `hefesto route TASK --dry-run` (incluyendo `toda la skill (prohibidos: …)`).
- **Sincronización desde commits fijados (`TASK-1505`, `hefesto/skill_catalog.py`, `hefesto/skills.py`, `hefesto/cli.py`, `catalog/packs.toml`):** Soporte de `commit` en `skills.fetch`, función `skill_catalog.sync()` y subcomando `hefesto skill sync` que descargan cada skill en su commit fijado y la promueven solo si el commit coincide y no hay riesgos ni hallazgos altos de AgentShield (omitiendo tools y sin ejecutar nunca `npx skills add` ni instaladores), además de alinear el pack `design` de `catalog/packs.toml` con los nombres reales de `taste-skill`.
- **AgentShield opcional antes de promover y en `doctor` (`TASK-1506`, `hefesto/skill_auto.py`, `hefesto/skills.py`, `hefesto/doctor.py`):** Función `skills.agentshield_scan(path)` que ejecuta el binario instalado `agentshield` (nunca vía `npx`) con `shell=False` y fallo cerrado ante errores, descartando skills con hallazgos `high` o `critical` tanto en `skill_catalog.sync` como en `skill_auto.ensure`, e integración informativa en `hefesto doctor` con sugerencia de `agentshield scan --path .claude`.
- **Documentación y protocolo actualizados (`TASK-1507`, `README.md`, `CHANGELOG.md`, `prompts/protocol/plan.md`):** Nueva subsección «Catálogo de skills por rol y modo (`catalog/skills.toml`)» y tabla resumida en `README.md`, incorporación del campo `kind` en `prompts/protocol/plan.md` y registro de la Fase 15 en `CHANGELOG.md`.
- **Aislamiento del contrato antiguo de la sección de skills (`TASK-1508`, `tests/test_skill_select.py`):** Aislamiento de `test_no_section_without_selected_skills` respecto al catálogo real sustituyendo `skill_catalog.load` por un catálogo vacío para que las tareas visuales de prueba sin skills locales sigan verificando la omisión de la sección.

### Aprendizaje

- **Contratos del aprendizaje (`TASK-1401`, `TASK-1410`, `tests/test_learning.py`):** Suite de contratos para el extractor de lecciones, promoción a global y borradores de skills, selección de lecciones y reglas del stack en el paquete, enrutado por historial `pass@k`, revisión adversarial `--challenge`, avisos de escritorio `[notify]` y piloto automático `autopilot` (incluyendo la llegada al bloqueo por el camino real en `test_refuses_with_blocked_task`).
- **Extractor determinista de lecciones (`TASK-1402`, `hefesto/learning.py`, `hefesto/memory.py`, `hefesto/workflow.py`, `hefesto/cli.py`):** Registro de cada fallo (`fail`, `verify`, `review`) con error redactado en `.hefesto/logs/failures.jsonl` (`workflow.register_failure`); `learning.extract(project)` y `hefesto learn extract` generan o actualizan sin LLM notas candidatas en `~/hefesto/memory/_pendientes/` con `confianza` (`0.3` → `0.9` según fuentes distintas `<proyecto>:<TASK>`), `alcance: proyecto`, `stack`, `tipo: errores-resueltos`, `tarea`, `fuentes` y `clave`, sin tocar notas aprobadas.
- **Promoción a global y borradores de skills (`TASK-1403`, `hefesto/learning.py`, `hefesto/cli.py`):** `learning.global_candidates()` propone en `memory/_pendientes/` como `alcance: global` las lecciones aprobadas de alcance proyecto repetidas en 2 o más proyectos; `learning.skill_drafts(min_repeats=3, min_confidence=0.7)` agrupa lecciones aprobadas confiables del mismo stack y escribe borradores `SKILL.md` en `skills/_proposals/<nombre>/` sin reescribir existentes ni promover automáticamente; `hefesto learn skills` ejecuta ambos pasos.
- **Lecciones relevantes y reglas del stack en el paquete (`TASK-1404`, `hefesto/packet.py`, `hefesto.toml`):** `packet._memory_entries` puntúa bloques de `DECISIONS.md` y `LEARNINGS.md` por rutas, etiquetas `#etiqueta` y términos del título dentro de `memory.max_chars`; `packet.stack_rules` incorpora bajo `## Reglas del stack` los `.md` de `common` y de las carpetas del stack detectado configuradas en `[packet] rules_roots` dentro de `packet.rules_max_chars` (`4000`).
- **Enrutado por historial con `pass@k` (`TASK-1405`, `hefesto/router.py`, `hefesto/config.py`, `hefesto.toml`, `hefesto/cli.py`):** Con `[routing] history = true` (por defecto `false`) y `min_samples = 5`, `router.plan_route` reordena los modelos cualificados de la cadena del rol por `(pass@k, pass@1)` desde `logs/runs.jsonl` (`router.success_stats`), respetando cooldowns, allowlist e independencia del revisor; `hefesto route TASK --dry-run` muestra las cifras.
- **Revisión adversarial de la instrucción (`TASK-1406`, `hefesto/router.py`, `hefesto/cli.py`, `hefesto/adapters/base.py`):** `hefesto run ROL "…" --challenge` solicita antes de delegar una crítica en solo lectura (`HEFESTO_ROLE=challenge`) a otro proveedor disponible, la guarda en `logs/challenges/`, la muestra en `stderr`, la expone en el JSON de salida y la añade a la instrucción bajo `## Crítica previa (otro proveedor)` sin sumar intentos.
- **Avisos de escritorio (`TASK-1407`, `hefesto/notify.py`, `hefesto/cli.py`, `hefesto/config.py`, `hefesto.toml`, `hefesto/workflow.py`, `hefesto/acceptance.py`, `hefesto/router.py`):** Con `[notify] enabled = true` (por defecto `false`), `notify.event` lanza avisos de escritorio (`blocked`, `trust`, `finish` y `quota`) mediante PowerShell/`NotifyIcon` en Windows, `osascript` en macOS o `notify-send` en Linux sin usar shell ni lanzar excepciones; `hefesto notify test` comprueba el envío.
- **Piloto automático con el planificador del sistema (`TASK-1408`, `hefesto/autopilot.py`, `hefesto/cli.py`):** `hefesto autopilot schedule|status|cancel` programa, consulta o cancela una única ejecución de `hefesto loop` a la hora local de `earliest_cooldown` mediante `schtasks` en Windows o `crontab` en Linux/macOS (con retirada automática tras correr una vez y sin daemon), negándose ante tareas bloqueadas o `verify` sin confiar.
- **Documentación y protocolo actualizados (`TASK-1409`, `README.md`, `CHANGELOG.md`, `prompts/protocol/retro.md`):** Nueva sección «Aprendizaje» y tabla de configuración en `README.md`, actualización del paso `prompts/protocol/retro.md` con `hefesto learn extract` y `hefesto memory review`, y registro de la Fase 14 en `CHANGELOG.md`.

### Dependencias compartidas en los worktrees

- **Contratos de enlaces en worktrees (`TASK-1301`, `tests/test_worktree_links.py`):** Suite de contratos para el enlazado de carpetas ignoradas, validación de rutas seguras, preservación del contenido al eliminar worktrees e integración en `finish`, fase y paralelo.
- **Enlaces y borrado seguro (`TASK-1302`):** Nueva clave `execution.worktree_links` (por defecto `[]`), con validación de rutas seguras. `gitops.link_worktree` enlaza carpetas existentes e ignoradas por git mediante junctions en Windows o symlinks en el resto; `gitops.remove_worktree` retira los enlaces antes del borrado, preservando su contenido.
- **Integración en worktrees (`TASK-1303`):** Dependencias compartidas en el worktree temporal de `finish` antes de la suite y los `verify`, en el de fase y en los de tareas en paralelo. Todos los borrados pasan por `gitops.remove_worktree`.
- **Documentación actualizada (`TASK-1304`, `README.md`, `CHANGELOG.md`):** Documentación de `execution.worktree_links`, uso en worktrees y borrado seguro en `README.md` y registro de cambios en `CHANGELOG.md`.

### Instalación automática de skills

- **Contratos de instalación automática (`TASK-1201`, `tests/test_skill_auto.py`):** Suite de contratos para la búsqueda, filtrado por calidad, descarte ante riesgos, promoción sin preguntar y barreras de seguridad (ADR 2026-10-16).
- **Búsqueda, filtrado, auditoría y promoción automática (`TASK-1202`, `hefesto/skill_auto.py`, `hefesto.toml`, `hefesto/config.py`):** Función `skill_auto.ensure(project, cfg, role, task)` gobernada por `[skills_auto]` (`enabled = true`, `min_installs = 1000`, `min_stars = 100`, `max_per_task = 1`, `good_score = 6`, `search_ttl_hours = 24`) que busca en `skills.sh` con las dos primeras palabras clave de la tarea cuando ninguna de las skills que la selección elige para la tarea (las mismas que muestra `hefesto skill suggest`) alcanza `good_score`, descarta candidatas con métricas desconocidas o bajas, intenta en cada ejecución (`start` o `skill auto`) hasta 3 descargas con `skills.fetch` y hasta `max_per_task` instalaciones (límite por ejecución, no total acumulado de la tarea), elimina propuestas con cualquier riesgo y promueve las limpias a `~/hefesto/skills/promoted` registrando todo en `skills/auto.jsonl`, sin ejecutar nunca `npx skills add` ni instalar desde un trabajador delegado (`HEFESTO_ROLE`).
- **Integración en `start` y subcomando `hefesto skill auto TASK` (`TASK-1203`, `hefesto/cli.py`):** Invocación automática en `hefesto start TASK` (sin alterar su código de salida ante errores de red, `npx` o `git`) y comando bajo demanda `hefesto skill auto TASK`.
- **Documentación y protocolo actualizados (`TASK-1204`, `README.md`, `CHANGELOG.md`, `prompts/protocol/next.md`):** Documentación del circuito automático y la tabla `[skills_auto]` en `README.md`, y actualización de `prompts/protocol/next.md` para reflejar que `start` ya instala automáticamente las skills que falten.

### Skills en el paquete de tarea

- **Descubrimiento y selección determinista (`hefesto/skill_select.py`):** Descubrimiento de skills instaladas en carpetas del proyecto (`.claude/skills`, `.agents/skills`), promovidas (`~/hefesto/skills/promoted`), framework (`skills/`) y carpetas del usuario configurables (`skills_selection.user_roots`, por defecto `["~/.claude/skills", "~/.codex/skills"]`), deduplicando por nombre en ese orden de preferencia (`proyecto` > `promovida` > `framework` > `usuario`).
- **Puntuación por palabras clave y configuración `[skills_selection]`:** Selección sin LLM mediante coincidencia de palabra entera entre palabras clave de la tarea (título, `accept`, extensiones de `files` y `role`) y los metadatos de cada skill, donde cada palabra clave suma una sola vez en el primer campo donde casa (`name` +3, si no `tags` +2, si no `description` +1; no se acumulan), gobernada por `enabled`, `max_skills`, `min_score`, `max_chars_per_skill`, `user_roots` y `exclude` (excluyendo siempre las skills de protocolo).
- **Campo `skills` en el ROADMAP (`hefesto/roadmap.py`):** Soporte para el campo opcional `- skills: a, b` en las tareas del ROADMAP (`Task.skills`), incluyendo siempre en primer lugar las skills fijadas (también con `enabled = false` o aunque superen el tope total `max_skills`, salvo las listadas en `exclude`; las automáticas solo ocupan los huecos libres que dejan las fijadas hasta `max_skills`, p. ej. con `max_skills = 3` y 2 fijadas entra como mucho 1 automática).
- **Inyección saneada en el paquete del trabajador (`hefesto/packet.py`):** Inclusión de la sección `## Skills que aplican (síguelas)` con nombre, origen, motivos y el cuerpo de `SKILL.md` saneado, con secretos redactados y recortado a `max_chars_per_skill`, con prioridad de recorte tras la memoria y antes que los ficheros de la tarea.
- **Sugerencia de skills y visibilidad en enrutado (`skill suggest` y `route`):** Nuevo subcomando `hefesto skill suggest TASK` para inspeccionar las skills locales elegidas con su puntuación y motivo, opción `--online` que propone candidatas en `skills.sh` con nivel de confianza y comando `hefesto skill fetch` (sin descargar ni promover automáticamente), y visualización de las skills del paquete en `hefesto route TASK --dry-run`.
- **Protocolo y documentación actualizados:** Actualización de `prompts/protocol/plan.md`, `prompts/protocol/next.md` y `README.md` con las pautas de uso de `skills:` y `hefesto skill suggest`.

## v2.1.0 — 2026-10-14

### Hito 1 — Núcleo en serie
- **Núcleo determinista:** Framework multiagente que aprovecha suscripciones existentes de Claude, ChatGPT (Codex) y Gemini/agy sin costes de API.
- **Máquina de estados atómica:** Control de ciclo de vida en `state.json` con escrituras seguras, lock contra concurrencia accidental y circuit breaker determinista al tercer intento fallido.
- **ROADMAP estructurado:** Tareas tipadas por fase con `verify`, `files`, `role` y `size`, aplicando el principio de contrato primero (`tests/`).
- **Sistema de confianza (`trust`):** Validación y control estricto de comandos `verify` antes de su ejecución.
- **Aislamiento en Git y guardián:** Rama por fase (`hefesto/<fase>`), soporte para `isolation: worktree`, guardián de seguridad (`guard.py`) que bloquea secretos y modificaciones no autorizadas, checkpoints limpios y comando `finish` con confirmación humana.
- **Cadena de evidencias encadenadas:** Hashes criptográficos SHA-256 enlazados en `evidence/` para auditoría y reproducibilidad completa del trabajo realizado.
- **Adaptadores multi-proveedor:** Adaptadores para Claude Code, Codex CLI y Gemini CLI, con gestión de paquetes de contexto acotados (`packet`), enrutado fallback y control de cooldowns por proveedor.

### Hito 2 — Multi-orquestador y autonomía
- **Orquestador intercambiable:** Soporte completo para que Claude Code, Codex CLI o Gemini CLI conduzcan el ciclo (`/hefesto-next`, `$hefesto-next`, `/hefesto:next`).
- **Sincronización unificada (`sync`):** Generación automática de skills, subagentes, comandos de herramientas y hooks para cada CLI desde una única fuente de verdad (`prompts/protocol/`), preservando ediciones manuales.
- **Ciclo autónomo (`loop`):** Ejecución desatendida con límites de tareas (`--max-tasks`), turnos (`--max-turns`), parada limpia mediante archivo `STOP` (`hefesto stop`) y relevo automático de orquestador (`--orchestrator auto`).
- **Relevo por cuota y persistencia:** Comando `handoff` y recuperación con `hefesto resume`, registro continuo con `hefesto note`, y preflight de cuota (`providers check`) sin consumir intentos de tarea al agotarse un proveedor.
- **Skills del framework:** Skills nativas integradas: `git-checkpointer`, `test-runner`, `skill-creator`, `retro`, `frontend-taste`, `motion-system` y `ui-anatomy`.

### Hito 3 — Distribución y ergonomía
- **Distribución e instalación universal:** Script `install.sh` idempotente para Linux, macOS, WSL y Windows nativo (Git Bash), con soporte para ejecutables en `~/.local/bin` (`hefesto` y `hefesto.cmd`).
- **Arranque inteligente (`hefesto bootstrap`):** Detección determinista entre crear proyecto (`init`), continuar tarea (`resume`) o mejorar código existente (`adopt`).
- **Adopción de proyectos existentes (`hefesto adopt`):** Detección de stack técnico (Python, Node, Flutter, Rust, Go) y propuesta de roadmap sin alterar el código existente.
- **Actualización y migración (`self-update` y `migrate`):** Actualización interactiva a tags oficiales con visualización previa de CHANGELOG (`hefesto self-update`) y migración automática de proyectos con respaldo en `.hefesto/backups/` (`hefesto migrate`).
- **Modo local (`install_mode: local`):** Instalación predeterminada que ubica todo dentro de `.hefesto/` y `.git/info/exclude`, manteniendo `git status` limpio y sin subir configuración de Hefesto a GitHub.
- **Una sola autorización inicial:** Flujo `bootstrap --yes`, preconfiguración de permisos para Claude Code y barreras de seguridad deterministas que eliminan confirmaciones redundantes.
- **Verificación segura automática (`auto_safe`):** Aprobación autónoma de comandos estándar de test, lint y build (`is_safe_verify`), reservando la aprobación humana interactiva únicamente para comandos potencialmente destructivos o con acceso a red.
- **Revisor independiente:** Enrutamiento de `hefesto run reviewer` que omite automáticamente a los proveedores autores de la tarea en curso.
- **Adaptador `agy` endurecido:** Adaptador reforzado para el entorno Google Antigravity CLI.

### Hito 4 — Ecosistema, paralelismo y validación final
- **Ecosistema de skills y packs:** Catálogo curado de packs (`pack list|enable|disable|update`), búsqueda de skills locales y públicas (`skill find`), descarga segura a `_proposals/` con informe automatizado de riesgos (`skill fetch`), promoción interactiva (`promote`), y pack `context` con integración de Graphify para análisis estructural de código sin consumo de LLM.
- **Aislamiento con worktrees fuera del proyecto:** Creación de worktrees en `~/.hefesto/worktrees/` fuera del árbol del repositorio, evitando interferencias con la copia principal y asegurando que herramientas como `agy` resuelvan limpiamente la raíz de trabajo.
- **Integración y finalización atómica (`finish`):** Validación completa de precondiciones, conflictos y cadena de evidencias antes de realizar modificaciones en la copia principal; si falla alguna comprobación, el espacio de trabajo permanece inalterado.
- **Mantenimiento y reversión (`clean` y `discard`):** Comando `hefesto clean` para eliminar worktrees y ramas `hefesto/*` huérfanas sin cambios no guardados; comando `hefesto discard` para revertir tareas de forma atómica (código y evidencia) o descartar fases enteras dejando constancia justificada en `DECISIONS.md`.
- **Evidencias numeradas y encadenadas:** Evidencias con número de secuencia (`seq`), hash del commit resultante, hash criptográfico de la evidencia previa (`prev_sha256`) y seguimiento de cabeza local (`evidence_head`) para auditoría e integridad criptográfica estricta.
- **Scheduler paralelo con concurrencia adaptativa por modelo:** Comando `hefesto parallel` que ejecuta lotes de tareas independientes en worktrees disjuntos respetando límites globales (`max_parallel_tasks`) y por modelo (`max_parallel_per_model`); adaptación dinámica de concurrencia al 50% ante `rate_limit` por modelo con recuperación tras éxitos; integración serial en la rama de la fase marcando conflictos como `[!]` sin abortar el resto del lote. Simulación previa con `hefesto route --dry-run`.
- **Memoria técnica global entre proyectos:** Notas locales o propuestas globales (`hefesto remember`), circuito de revisión humana obligatoria (`hefesto memory review`), búsqueda textual (`hefesto memory search`), saneamiento de duplicados (`hefesto memory prune`), e inyección contextual de notas relevantes en `resume` y paquetes de tarea.
- **Supervisión de límites y actividad (`limits`, `jobs`, `watch` y `statusline`):** Comando `hefesto limits` para lectura offline de límites de 5 h y semanal de Codex y Claude Code; comando `hefesto jobs` con visualización tabular limpia de agentes activos y última línea de actividad legible; monitor en directo `hefesto watch`; y puente `hefesto statusline` para la línea de estado de Claude Code.
- **Diagnóstico y robustez:** `hefesto doctor` ampliado con comprobación de CPU y memoria RAM disponible para cálculo de concurrencia recomendada; guarda de contratos en `review` adaptada para permitir enmiendas legítimas al rol Core; comando `fail` idempotente tras revisión negativa sin duplicar conteo de intentos.
- **Suite de demostración y validación final:** Comando `python tools/dev.py demo` que valida en un entorno temporal aislado tanto el ciclo serie completo como una fase paralela de 3 tareas con conflicto de rebase intencionado; suite de 427 tests automatizados en verde.

### Desviaciones conocidas / Notas
- **CLI gemini para cuentas individuales:** Google ha retirado la CLI directa de Gemini para cuentas personales; se debe utilizar el adaptador `agy` (Antigravity CLI).
- **Límites de uso en Claude y Gemini:** Las CLIs no proporcionan API para consultar la cuota restante (`unknown` en preflight y `hefesto limits`).
- **PowerShell `--add-to-path`:** La rama de PowerShell de `install.sh` en Windows interactúa con el registro del entorno del usuario pero no está cubierta por tests en CI para proteger el sistema host.
- **Pack `memory` (basic-memory):** Versión externa sin fijar; opera de forma predeterminada mediante el flujo nativo de archivos auditables en Markdown.
