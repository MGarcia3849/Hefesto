"""Permisos headless explícitos por rol y señales de la cadena del proyecto."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from hefesto import config, gitops, loop, packet, util
from hefesto.adapters.base import ORCHESTRATOR_SHELL, Call
from hefesto.adapters.claude import ClaudeAdapter
from hefesto.adapters.claude_permissions import READ_COMMANDS, allowed_tools
from tests.helpers import HefestoTestCase


class AgentPermissionsTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir()

    def mark(self, name: str) -> None:
        (self.project / name).write_text("", encoding="utf-8")

    def read_command_covered(self, command: str, tools: list[str]) -> bool:
        """Modelo acotado: parte simple, sin redirecciones, y prefijo con límite de palabra.

        No sustituye al analizador de shell de Claude ni ejecuta las órdenes del log.
        """
        if re.search(r"[<>;&|]", command):
            return False
        prefixes = [tool[5:-3] for tool in tools if tool.startswith("Bash(")]
        return any(command == p or command.startswith(p + " ") for p in prefixes)

    def test_read_commands_cover_real_mi_app_log(self) -> None:
        commands = (
            "cd /c/Users/usuario/Documents/GitHub/MI-APP && hefesto status; "
            "ls .hefesto; cat .hefesto/ROADMAP.md 2>/dev/null | head -200",
        )
        for role in ("core", "runner", "forge", "visual"):
            tools = allowed_tools(role, self.project)
            for command in commands:
                for part in re.split(r"&&|;|\|", command):
                    part = re.sub(r"\s+2>/dev/null\b", "", part).strip()
                    with self.subTest(role=role, part=part):
                        self.assertTrue(self.read_command_covered(part, tools))

    def test_read_permissions_are_bounded_prefixes(self) -> None:
        read_commands = ("cd", "pwd", "ls", "cat", "head", "tail", "wc", "grep",
                         "echo", "cut", "tr", "stat", "which", "type")
        for role in ("core", "runner", "forge", "visual"):
            tools = allowed_tools(role, self.project)
            for command in read_commands:
                with self.subTest(role=role, command=command):
                    self.assertIn(f"Bash({command}:*)", tools)
            prefixes = [tool[5:-3] for tool in tools if tool.startswith("Bash(")]
            for command in ("sed -i s/a/b/ f", "find . -delete", "cat a > b", " ".join(("rm", "-rf", ".")),
                            "xargs", "mv", "cp", "tee", "chmod", "curl", "wget", "sed"):
                with self.subTest(role=role, command=command):
                    self.assertFalse(self.read_command_covered(command, tools))
            # Las reglas son prefijos: Claude comprueba además la sintaxis de la shell.
            # La redirección no forma parte de ningún permiso de lectura concedido.
            self.assertFalse(any(">" in p or "<" in p for p in prefixes))

    def test_commands_with_write_or_execution_options_are_not_authorized(self) -> None:
        commands = (
            "sed -n 200,400p .hefesto/ROADMAP.md",
            "sed -n -i s/a/b/ f", "sed -n 'w output' input", "sed -n 'e pwd' input",
            "sort -o output input", "uniq a b", "rg --pre program pattern input",
            "diff -l a b", "diff --paginate a b", "file -C -m magic", "file -z input.gz",
        )
        for role in ("core", "runner", "forge", "visual"):
            tools = allowed_tools(role, self.project)
            for command in (*commands, "sed", "sort", "uniq", "rg", "diff", "file"):
                with self.subTest(role=role, command=command):
                    self.assertFalse(self.read_command_covered(command, tools))

    def test_grep_has_no_invented_exec_permission(self) -> None:
        # grep no ofrece -exec ni --exec. El permiso de prefijo sí acepta
        # cualquier argumento; no simular aquí un filtro que Claude no aplica.
        for role in ("core", "runner", "forge", "visual"):
            tools = allowed_tools(role, self.project)
            with self.subTest(role=role):
                self.assertIn("Bash(grep:*)", tools)
                self.assertNotIn("Bash(grep -exec:*)", tools)
                self.assertNotIn("Bash(grep --exec:*)", tools)

    def test_edit_role_packets_include_reading_guidance(self) -> None:
        guidance = ("Para leer ficheros usa las herramientas Read, Grep y Glob. "
                    "En la terminal, un comando por llamada, sin cd encadenado ni tuberías cuando no hagan falta.")
        for role in ("core", "runner", "forge", "visual"):
            with self.subTest(role=role):
                built = packet.build(self.project, config.load(None), role, "implementa", None,
                                     None, None, "claude:sonnet", self.project)
                self.assertIn(guidance, built.text)

    def test_edit_roles_have_tools_and_only_routine_hefesto_and_git(self) -> None:
        for role in ("core", "runner", "forge", "visual"):
            with self.subTest(role=role):
                tools = allowed_tools(role, self.project)
                self.assertTrue({"Read", "Edit", "Write", "Grep", "Glob", "NotebookEdit"} <= set(tools))
                for command in ("status", "resume", "next", "note", "prompt", "approval list"):
                    self.assertIn(f"Bash(hefesto {command}:*)", tools)
                    directory = self.project.resolve().as_posix()
                    self.assertIn(f'Bash(hefesto -C "{directory}" {command}:*)', tools)
                for command in ("status", "diff", "log", "show", "ls-files"):
                    self.assertIn(f"Bash(git {command}:*)", tools)

    def test_missing_markers_authorize_no_project_toolchain(self) -> None:
        tools = allowed_tools("runner", self.project)
        self.assertFalse(any(re.match(r"Bash\((flutter|dart|npm|npx|pnpm|yarn|python|pytest|cargo|go|gradlew)", tool)
                             for tool in tools))

    def test_each_toolchain_is_detected_independently(self) -> None:
        cases = {
            "pubspec.yaml": ("flutter test", "flutter analyze", "flutter build", "dart test", "dart analyze",
                             "dart compile", "dart format", "dart fix"),
            "package.json": tuple(f"{manager} {command}" for manager in ("npm", "pnpm", "yarn")
                                  for command in ("test", "run test", "run lint", "run build"))
                            + ("npx --no-install vitest run", "npx --no-install jest"),
            "pyproject.toml": ("python -m pytest", "python -m unittest", "python3 -m unittest", "pytest"),
            "setup.py": ("python -m unittest",),
            "requirements.txt": ("python -m pytest",),
            "requirements-dev.txt": ("pytest",),
            "gradlew": ("./gradlew test", "./gradlew assemble", "gradlew test"),
            "Cargo.toml": ("cargo test", "cargo build", "cargo check"),
            "go.mod": ("go test", "go build", "go vet"),
        }
        for marker, commands in cases.items():
            with self.subTest(marker=marker):
                self.mark(marker)
                tools = allowed_tools("forge", self.project)
                for command in commands:
                    self.assertIn(f"Bash({command}:*)", tools)
                if marker == "pubspec.yaml":
                    for dangerous in ("dart run", "dart pub"):
                        self.assertFalse(self.read_command_covered(dangerous, tools))
                (self.project / marker).unlink()

    def test_current_python_interpreter_is_supported(self) -> None:
        from pathlib import Path

        self.mark("pyproject.toml")
        self.assertIn(f'Bash("{Path(sys.executable).as_posix()}" -m unittest:*)',
                      allowed_tools("runner", self.project))

    def test_directories_are_not_toolchain_markers(self) -> None:
        baseline = allowed_tools("runner", self.project)
        (self.project / "package.json").mkdir()
        (self.project / "requirements.txt").mkdir()
        self.assertEqual(allowed_tools("runner", self.project), baseline)

    def test_no_unbounded_shell_or_dangerous_prefixes_even_with_all_toolchains(self) -> None:
        for marker in ("pubspec.yaml", "package.json", "pyproject.toml", "gradlew", "Cargo.toml", "go.mod"):
            self.mark(marker)
        tools = allowed_tools("core", self.project)
        self.assertEqual(len(tools), len(set(tools)))
        for tool in tools:
            with self.subTest(tool=tool):
                if not tool.startswith("Bash("):
                    continue
                self.assertRegex(tool, r"^Bash\(.+:\*\)$")
                prefix = tool[5:-3]
                self.assertNotIn("*", prefix)
                self.assertNotRegex(prefix, r"(?i)\b(push|reset|checkout|rm|curl|wget|Invoke-WebRequest)\b")
                self.assertNotIn(prefix, ("hefesto", "hefesto -C", "git", "python", "npm run", "npx"))

    def test_unsafe_directory_cannot_inject_permission_patterns(self) -> None:
        tools = allowed_tools("runner", self.project / 'unsafe*')
        self.assertFalse(any("hefesto -C" in tool for tool in tools))

    def test_review_and_unknown_roles_get_only_read_tools(self) -> None:
        self.mark("package.json")
        for role in ("reviewer", "challenge", "unknown"):
            self.assertEqual(allowed_tools(role, self.project), ["Read", "Grep", "Glob"])

    def test_command_passes_explicit_permissions_and_defaults_to_runner(self) -> None:
        adapter = ClaudeAdapter(config.load(None))
        for role in ("core", "runner", "forge", "visual", ""):
            with self.subTest(role=role):
                call = Call(role, "implementa", None, "permissions", "", self.project, self.project)
                argv = adapter.command("claude", call)
                self.assertEqual(argv[argv.index("--allowedTools") + 1],
                                 " ".join(allowed_tools(role or "runner", self.project)))
                self.assertIn("acceptEdits", argv)
        for role in ("reviewer", "challenge"):
            call.role = role
            argv = adapter.command("claude", call)
            self.assertIn("plan", argv)
            self.assertNotIn("--allowedTools", argv)

    def test_orchestrator_keeps_existing_permissions_and_max_turns(self) -> None:
        call = Call("core", "coordina", None, "permissions", "", self.project, self.project,
                    orchestrator=True, max_turns=12)
        argv = ClaudeAdapter(config.load(None)).command("claude", call)
        allowed = re.findall(r"Bash\([^)]*\)", argv[argv.index("--allowedTools") + 1])
        for command in ORCHESTRATOR_SHELL:
            self.assertIn(f"Bash({command}:*)", allowed)
        self.assertEqual(argv[argv.index("--max-turns") + 1], "12")

    def test_orchestrator_reads_task_worktree_from_mi_app_log(self) -> None:
        """Regresión MI-APP (run a5a3ecd3bf11): `hefesto start` crea el worktree fuera del cwd."""
        call = Call("core", "coordina", None, "permissions", "", self.project, self.project,
                    orchestrator=True, max_turns=6)
        argv = ClaudeAdapter(config.load(None)).command("claude", call)
        root = gitops.worktree_root(self.project)
        self.assertIn("--add-dir", argv)
        added = Path(argv[argv.index("--add-dir") + 1]).resolve()
        self.assertEqual(added, root)
        self.assertTrue(root.is_dir())
        # Nunca el home ni todo el directorio de estado: solo los worktrees de este proyecto.
        self.assertNotEqual(added, util.state_home().resolve())
        self.assertNotEqual(added, Path.home().resolve())
        allowed = re.findall(r"Bash\([^)]*\)", argv[argv.index("--allowedTools") + 1])
        for command in READ_COMMANDS:
            self.assertIn(f"Bash({command}:*)", allowed)
        for unsafe in ("sed", "find", "rm", "xargs", "python"):
            self.assertNotIn(f"Bash({unsafe}:*)", allowed)
        # Las órdenes reales que se denegaron en el log ya quedan cubiertas.
        for command in ('echo "exit=$?"', "ls lib/core/theme test/contract",
                        'grep -n "TASK-002" -A25 .hefesto/ROADMAP.md', "head -40"):
            self.assertTrue(self.read_command_covered(command.replace("$?", "x"), allowed), command)

    def test_autonomy_prompt_asks_for_read_tools_and_one_command(self) -> None:
        self.assertIn("Read, Grep y Glob", loop.AUTONOMY)
        self.assertIn("un comando por llamada", loop.AUTONOMY)

    def test_edit_workers_in_worktree_can_read_main_project(self) -> None:
        workdir = gitops.worktree_root(self.project) / "TASK-5109"
        workdir.mkdir(parents=True)
        for role in ("core", "runner", "forge", "visual"):
            with self.subTest(role=role):
                call = Call(role, "implementa", None, "permissions", "", workdir, self.project)
                argv = ClaudeAdapter(config.load(None)).command("claude", call)
                self.assertEqual(argv[argv.index("--add-dir") + 1], str(self.project.resolve()))

    def test_workers_outside_worktrees_and_reviewers_get_no_extra_directory(self) -> None:
        workdir = gitops.worktree_root(self.project) / "TASK-5109"
        workdir.mkdir(parents=True)
        for role, directory in (("runner", self.project), ("runner", self.tmp / "other"),
                                ("reviewer", workdir), ("challenge", workdir), ("unknown", workdir)):
            with self.subTest(role=role, directory=directory):
                call = Call(role, "trabaja", None, "permissions", "", directory, self.project)
                argv = ClaudeAdapter(config.load(None)).command("claude", call)
                self.assertNotIn("--add-dir", argv)
                if call.read_only:
                    self.assertIn("plan", argv)
                    self.assertNotIn("--allowedTools", argv)

    def test_worker_never_adds_home_state_home_or_filesystem_root(self) -> None:
        workdir = gitops.worktree_root(self.project) / "TASK-5109"
        workdir.mkdir(parents=True)
        for project in (Path.home(), util.state_home(), Path(self.project.anchor)):
            with self.subTest(project=project):
                call = Call("runner", "implementa", None, "permissions", "", workdir, project)
                argv = ClaudeAdapter(config.load(None)).command("claude", call)
                self.assertNotIn("--add-dir", argv)
