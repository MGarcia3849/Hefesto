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


class PreexistingAnimationControllerRefactorTests(HefestoTestCase):
    """Refactorización segura de AnimationController preexistente (TASK-5402)."""

    def test_exact_casino_stats_marquee_diff_removes_repeat_for_reduced_motion(self) -> None:
        diff = (
            "diff --git a/lib/ui/views/shared/casino_stats_marquee.dart b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "index 1111111..2222222 100644\n"
            "--- a/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "+++ b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "@@ -20,7 +20,15 @@\n"
            "   void initState() {\n"
            "     super.initState();\n"
            "-    _controller = AnimationController(vsync: this, duration: _clock)..repeat();\n"
            "+    _controller = AnimationController(vsync: this, duration: _clock);\n"
            "   }\n"
            "+\n"
            "+  @override\n"
            "+  void didChangeDependencies() {\n"
            "+    super.didChangeDependencies();\n"
            "+    if (!QasesMotion.reduced(context)) {\n"
            "+      _controller.repeat();\n"
            "+    }\n"
            "+  }\n"
        )
        self.assertEqual(approval.detect_motion(diff), [])

    def test_adding_new_animation_controller_without_removal_detects_motion(self) -> None:
        diff = (
            "diff --git a/lib/ui/views/shared/casino_stats_marquee.dart b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "index 1111111..2222222 100644\n"
            "--- a/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "+++ b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "@@ -20,6 +20,7 @@\n"
            "   void initState() {\n"
            "     super.initState();\n"
            "+    _controller = AnimationController(vsync: this, duration: _clock);\n"
            "   }\n"
        )
        findings = approval.detect_motion(diff)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["effect"], "animation")
        self.assertEqual(findings[0]["path"], "lib/ui/views/shared/casino_stats_marquee.dart")

    def test_adding_repeat_to_animation_controller_detects_motion(self) -> None:
        diff = (
            "diff --git a/lib/ui/views/shared/casino_stats_marquee.dart b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "index 1111111..2222222 100644\n"
            "--- a/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "+++ b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "@@ -20,7 +20,7 @@\n"
            "   void initState() {\n"
            "     super.initState();\n"
            "-    _controller = AnimationController(vsync: this, duration: _clock);\n"
            "+    _controller = AnimationController(vsync: this, duration: _clock)..repeat();\n"
            "   }\n"
        )
        findings = approval.detect_motion(diff)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["effect"], "animation")
        self.assertEqual(findings[0]["path"], "lib/ui/views/shared/casino_stats_marquee.dart")

    def test_removing_one_animation_controller_and_adding_two_reports_second_as_finding(self) -> None:
        diff = (
            "diff --git a/lib/ui/views/shared/casino_stats_marquee.dart b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "index 1111111..2222222 100644\n"
            "--- a/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "+++ b/lib/ui/views/shared/casino_stats_marquee.dart\n"
            "@@ -20,7 +20,8 @@\n"
            "   void initState() {\n"
            "     super.initState();\n"
            "-    _controller = AnimationController(vsync: this, duration: _clock)..repeat();\n"
            "+    _controller = AnimationController(vsync: this, duration: _clock);\n"
            "+    _second = AnimationController(vsync: this, duration: _clock);\n"
            "   }\n"
        )
        findings = approval.detect_motion(diff)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["effect"], "animation")
        self.assertIn("_second", findings[0]["evidence"])
