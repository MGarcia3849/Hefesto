"""Las fuentes estáticas no activan la barrera de movimiento (TASK-5113)."""

from __future__ import annotations

from pathlib import Path

from hefesto import approval
from tests.helpers import HefestoTestCase, git


def binary_diff(path: str) -> str:
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\nindex 0000000..e69de29\n"
            f"Binary files /dev/null and b/{path} differ\n")


class StaticFontMotionTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir()
        git(self.project, "init", "-q")
        (self.project / "README.md").write_text("base\n", encoding="utf-8")
        git(self.project, "add", "README.md")
        git(self.project, "commit", "-q", "-m", "base")
        self.base = git(self.project, "rev-parse", "HEAD")

    def test_binary_diff_of_static_font_formats_is_not_motion(self) -> None:
        for suffix in (".ttf", ".otf", ".woff", ".woff2"):
            path = "assets/fonts/Nunito-Variable" + suffix if suffix == ".ttf" else "fonts/sample" + suffix
            with self.subTest(path=path):
                self.assertEqual(approval.detect_motion(binary_diff(path)), [])

    def test_untracked_font_passes_motion_findings_and_gate(self) -> None:
        path = self.project / "assets" / "fonts" / "Nunito-Variable.ttf"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\x00\x01static font")
        self.assertEqual(approval.motion_findings(self.project, self.project, self.base, "checkpoint"), [])
        self.assertEqual(approval.gate(self.project, self.project, self.base, "web", "checkpoint"), [])

    def test_media_and_unknown_binary_still_detect_as_motion(self) -> None:
        for name in ("intro.mp4", "anim.gif", "image.webp", "model.glb", "custom.bin"):
            path = "assets/fx/" + name
            with self.subTest(path=path):
                findings = approval.detect_motion(binary_diff(path))
                self.assertEqual([finding["path"] for finding in findings], [path])
                self.assertEqual(findings[0]["effect"], "video" if name.endswith(".mp4") else
                                 "3d" if name.endswith(".glb") else
                                 "motion-graphic")
