"""Contratos de v2.5.1: alcance del gate de movimiento en tareas que no son de interfaz.

En v2.5.0 el gate de movimiento (`approval.gate`) se aplicaba a **toda** tarea, pero solo las tareas `app`/`web`
(`approval.KINDS`) admiten aprobaciones. Resultado: una tarea `backend` que toca código de un estudio de vídeo
(cadenas `.mp4`, filtros de transición de ffmpeg) quedaba bloqueada sin salida posible. Además el gate inspeccionaba
también los ficheros **ignorados** por git (p. ej. `dist/` que genera el build del verify), que nunca entran en el
commit, y bloqueaba por ellos.

Contrato que fijan estos tests (todo en `hefesto/approval.py`):

1. Ficheros ignorados. En tareas que no son de interfaz (`kind` fuera de `KINDS`) y en las etapas
   `design-pass`, `delegation`, `checkpoint` y `finish`, los ficheros sin seguimiento que git ignora
   (`.gitignore`) no se analizan: son salidas que regenera el build del verify, no trabajo de la tarea. En
   `deploy` sí se analizan. En tareas `app`/`web` no cambia nada: las salidas ignoradas se analizan en todas las
   etapas, con la exención por baseline de `delegation`/`checkpoint` (tests de `test_motion_gate_android`).
   Los ficheros nuevos **no** ignorados siguen analizándose siempre.
2. Tareas que no son de interfaz. Con `kind` fuera de `KINDS` (`backend`, `docs`, `infra` o el `code` por defecto
   de las llamadas sin tarea) y en una etapa distinta de `deploy`, el gate omite solo los hallazgos en **código
   fuente de servidor** (`approval.SERVER_SOURCE_SUFFIXES`: `.ts`, `.mts`, `.cts`, `.py`, `.go`, `.rs`, `.java`,
   `.kt`, `.rb`, `.php`, `.sh`, `.sql`…) cuya ruta no sea de interfaz según `roadmap._file_kind` (un
   `.component.ts` sigue analizándose). Todo lo demás (`.js`/`.mjs`, `.svg`, Lottie `.json`, `.dart`, `.astro`,
   medios binarios nuevos o modificados…) se analiza igual que antes. Un `.ts`/`.py` de backend que menciona
   `.mp4` o una transición de ffmpeg no se bloquea.
   En `deploy` no hay ninguna relajación: se analiza todo, sea cual sea el tipo.
3. Si una tarea que no es de interfaz introduce movimiento en una ruta de interfaz, se bloquea igual
   (`EXIT_BLOCKED`, ruta, efecto, «movimiento», `hefesto approval`) y el mensaje explica que la tarea debe ser
   `kind: app` o `kind: web` para poder aprobarlo.
4. Nada cambia para `app`/`web`: siguen analizándose todas las rutas, incluidos `.ts`/`.js`.
5. Un fichero bajo una ruta ignorada pero **con seguimiento** (añadido con `git add -f`, en el índice o ya
   commiteado) se analiza en todas las etapas: solo se omiten los ficheros sin seguimiento que git ignora.
"""

from __future__ import annotations

from hefesto.util import EXIT_BLOCKED, HefestoError
from tests.helpers import HefestoTestCase, git

BACKEND_LINE = 'const out = join(dir, `${s.id}-${key}.mp4`); // transition: xfade entre clips\n'
CSS_MOTION = ".hero { animation: latido 1s infinite; }\n"
ROADMAP = """# ROADMAP

## Fase 1 — Vídeo
- [ ] TASK-001: Servicio de vídeo
  - verify: `true`
  - files: src/video.service.ts, web/hero.css
  - role: runner
  - size: S
  - kind: backend
"""


def _approval():
    from hefesto import approval

    return approval


class MotionGateScopeTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        (self.project / ".hefesto" / "ROADMAP.md").write_text(ROADMAP, encoding="utf-8")
        gi = self.project / ".gitignore"
        gi.write_text((gi.read_text(encoding="utf-8") if gi.exists() else "") + "dist/\n", encoding="utf-8")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "base")
        self.base = git(self.project, "rev-parse", "HEAD")

    def write(self, rel: str, text: str) -> None:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def gate(self, kind: str, stage: str) -> list:
        return _approval().gate(self.project, self.project, self.base, kind, stage)

    def test_ignored_build_outputs_are_not_analysed_before_deploy_in_non_ui_tasks(self) -> None:
        self.write("dist/web/app.js", "el.animate([{opacity: 0}, {opacity: 1}], 300);\n")
        for kind in ("backend", "docs", "infra", "code"):
            for stage in ("design-pass", "delegation", "checkpoint", "finish"):
                with self.subTest(kind=kind, stage=stage):
                    self.assertEqual(self.gate(kind, stage), [])

    def test_ignored_build_outputs_still_block_ui_tasks_at_every_stage(self) -> None:
        self.write("dist/web/app.js", "el.animate([{opacity: 0}, {opacity: 1}], 300);\n")
        for kind in ("web", "app"):
            for stage in ("design-pass", "delegation", "checkpoint", "finish", "deploy"):
                with self.subTest(kind=kind, stage=stage), self.assertRaises(HefestoError) as ctx:
                    self.gate(kind, stage)
                self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
                self.assertIn("dist/web/app.js", str(ctx.exception))

    def test_ignored_build_outputs_are_still_analysed_at_deploy(self) -> None:
        self.write("dist/web/app.js", "el.animate([{opacity: 0}, {opacity: 1}], 300);\n")
        for kind in ("backend", "web"):
            with self.subTest(kind=kind), self.assertRaises(HefestoError) as ctx:
                self.gate(kind, "deploy")
            self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
            self.assertIn("dist/web/app.js", str(ctx.exception))

    def test_untracked_files_that_are_not_ignored_are_still_analysed(self) -> None:
        self.write("web/hero.css", CSS_MOTION)
        with self.assertRaises(HefestoError) as ctx:
            self.gate("web", "checkpoint")
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn("web/hero.css", str(ctx.exception))

    def test_backend_code_mentioning_video_is_not_blocked_in_backend_tasks(self) -> None:
        self.write("src/video.service.ts", BACKEND_LINE)
        self.write("scripts/musica.py", 'FILTER = "xfade=transition=fade"  # salida .mp4\n')
        for kind in ("backend", "docs", "infra", "code"):
            for stage in ("design-pass", "delegation", "checkpoint", "finish"):
                with self.subTest(kind=kind, stage=stage):
                    self.assertEqual(self.gate(kind, stage), [])

    def test_backend_code_is_fully_analysed_at_deploy(self) -> None:
        self.write("src/video.service.ts", BACKEND_LINE)
        with self.assertRaises(HefestoError) as ctx:
            self.gate("backend", "deploy")
        self.assertIn("src/video.service.ts", str(ctx.exception))

    def test_backend_task_still_checks_scripts_and_resources(self) -> None:
        samples = (("public/app.mjs", "gsap.to(el, {x: 5});\n"),
                   ("public/icono.svg", '<svg><animate attributeName="x"/></svg>\n'),
                   ("lib/vista.dart", "final c = AnimationController(vsync: this);\n"),
                   ("src/hero.component.ts", "this.el.nativeElement.animate([{opacity: 0}], 300);\n"))
        for rel, text in samples:
            with self.subTest(path=rel):
                self.write(rel, text)
                with self.assertRaises(HefestoError) as ctx:
                    self.gate("backend", "checkpoint")
                self.assertIn(rel, str(ctx.exception))
                (self.project / rel).unlink()

    def test_backend_task_modifying_a_tracked_media_file_is_blocked(self) -> None:
        (self.project / "assets").mkdir()
        media = self.project / "assets" / "intro.mp4"
        media.write_bytes(b"\0\0\0\x18ftypmp42 uno")
        git(self.project, "add", "assets/intro.mp4")
        git(self.project, "commit", "-qm", "medio")
        self.base = git(self.project, "rev-parse", "HEAD")
        media.write_bytes(b"\0\0\0\x18ftypmp42 dos")
        with self.assertRaises(HefestoError) as ctx:
            self.gate("backend", "checkpoint")
        self.assertIn("assets/intro.mp4", str(ctx.exception))

    def test_force_added_ignored_files_are_still_analysed(self) -> None:
        self.write("dist/web/app.js", "el.animate([{opacity: 0}, {opacity: 1}], 300);\n")
        git(self.project, "add", "-f", "dist/web/app.js")
        for stage in ("delegation", "checkpoint", "finish"):
            with self.subTest(stage=stage), self.assertRaises(HefestoError) as ctx:
                self.gate("web", stage)
            self.assertIn("dist/web/app.js", str(ctx.exception))
        git(self.project, "commit", "-qm", "forzado")
        with self.assertRaises(HefestoError):
            _approval().gate(self.project, self.project, self.base, "web", "finish")

    def test_backend_task_adding_motion_to_an_interface_file_is_blocked_with_kind_hint(self) -> None:
        self.write("src/video.service.ts", BACKEND_LINE)
        self.write("web/hero.css", CSS_MOTION)
        with self.assertRaises(HefestoError) as ctx:
            self.gate("backend", "checkpoint")
        text = str(ctx.exception)
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn("web/hero.css", text)
        self.assertIn("animation", text)
        self.assertIn("movimiento", text.lower())
        self.assertIn("hefesto approval", text)
        self.assertIn("kind: app", text)
        self.assertIn("kind: web", text)
        self.assertNotIn("src/video.service.ts", text)

    def test_backend_task_adding_a_media_file_is_blocked(self) -> None:
        (self.project / "assets").mkdir()
        (self.project / "assets" / "intro.mp4").write_bytes(b"\0\0\0\x18ftypmp42")
        with self.assertRaises(HefestoError) as ctx:
            self.gate("backend", "checkpoint")
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn("assets/intro.mp4", str(ctx.exception))

    def test_interface_tasks_keep_analysing_every_path(self) -> None:
        self.write("src/video.service.ts", BACKEND_LINE)
        for kind in ("app", "web"):
            with self.subTest(kind=kind), self.assertRaises(HefestoError) as ctx:
                self.gate(kind, "checkpoint")
            self.assertIn("src/video.service.ts", str(ctx.exception))
