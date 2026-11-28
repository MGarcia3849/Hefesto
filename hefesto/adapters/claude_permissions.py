"""Permisos explícitos para trabajadores Claude, independientes del trust de settings."""

from __future__ import annotations

import sys
from pathlib import Path


EDIT_ROLES = ("core", "runner", "forge", "visual")
READ_TOOLS = ("Read", "Grep", "Glob")
# Son reglas de prefijo: cualquier argumento queda autorizado. Excluir sed
# (incluso -n permite -i, w y e), sort (-o), uniq (segundo fichero de salida),
# rg (--pre ejecuta programas), diff (-l/--paginate ejecuta pr) y file
# (-C/--compile escribe; -z puede ejecutar descompresores). grep no tiene -exec.
# cd/pwd, ls, cat, head/tail, wc, grep, echo, cut/tr, stat, which y type
# solo cambian el directorio o consultan/formatean datos con sus opciones de shell Unix.
READ_COMMANDS = ("cd", "pwd", "ls", "cat", "head", "tail", "wc", "grep",
                 "echo", "cut", "tr", "stat", "which", "type")
HEFESTO_COMMANDS = ("status", "resume", "next", "note", "prompt", "approval list")


def allowed_tools(role: str, workdir: Path) -> list[str]:
    """Autoriza prefijos acotados; un rol desconocido recibe solo lectura.

    Estos permisos no sustituyen los hooks de Hefesto ni aíslan la ejecución de
    tests o scripts del proyecto. Nunca se autoriza un intérprete o gestor entero.
    """
    if role not in EDIT_ROLES:
        return list(READ_TOOLS)
    tools = ["Read", "Edit", "Write", "Grep", "Glob", "NotebookEdit"]
    commands = [f"hefesto {command}" for command in HEFESTO_COMMANDS]
    commands.extend(READ_COMMANDS)
    # No usar `hefesto -C:*`: también autorizaría trust, finish o approval approve.
    directory = workdir.resolve().as_posix()
    if not any(char in directory for char in '\"\n\r*?[]`$;|&<>!(){}\\'):
        commands.extend(f'hefesto -C "{directory}" {command}' for command in HEFESTO_COMMANDS)
    commands.extend(f"git {command}" for command in ("status", "diff", "log", "show", "ls-files", "rev-parse",
                                                        "merge-base"))
    if (workdir / "pubspec.yaml").is_file():
        commands.extend(f"flutter {command}" for command in ("test", "analyze", "build"))
        commands.extend(f"dart {command}" for command in ("test", "analyze", "compile", "format", "fix"))
    if (workdir / "package.json").is_file():
        for manager in ("npm", "pnpm", "yarn"):
            commands.append(f"{manager} test")
            commands.extend(f"{manager} run {script}" for script in ("test", "lint", "build"))
        # npx sin --no-install podría descargar y ejecutar paquetes de la red.
        commands.extend(f"npx --no-install {command}" for command in
                        ("vitest run", "jest", "eslint", "tsc"))
    if (any((workdir / name).is_file() for name in ("pyproject.toml", "setup.py"))
            or any(path.is_file() for path in workdir.glob("requirements*.txt"))):
        interpreters = ["python", "python3"]
        executable = Path(sys.executable).as_posix()
        if executable and not any(char in executable for char in '\"\n\r*?[]`$;|&<>!(){}\\'):
            interpreters.append(f'"{executable}"')
        commands.extend(f"{python} -m {module}" for python in interpreters for module in ("pytest", "unittest"))
        commands.append("pytest")
    if (workdir / "gradlew").is_file():
        commands.extend(f"{wrapper} {command}" for wrapper in ("./gradlew", "gradlew")
                        for command in ("test", "assemble"))
    if (workdir / "Cargo.toml").is_file():
        commands.extend(f"cargo {command}" for command in ("test", "build", "check"))
    if (workdir / "go.mod").is_file():
        commands.extend(f"go {command}" for command in ("test", "build", "vet"))
    return tools + [f"Bash({command}:*)" for command in dict.fromkeys(commands)]
