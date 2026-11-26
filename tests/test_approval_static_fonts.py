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


class DartAnimatedBuilderMotionRegressionTests(HefestoTestCase):
    """Los argumentos Dart animation: no deben absorber widgets estáticos (TASK-6001)."""

    def test_static_edits_inside_preexisting_animated_builder_are_not_motion(self) -> None:
        path = "lib/ui/views/game/game_view.dart"
        original = (
            "class GameView {\n"
            "  Widget build() => AnimatedBuilder(\n"
            "    animation: _glow,\n"
            "    builder: (_, __) {\n"
            "      return Container(child: Text('old'));\n"
            "    },\n"
            "  );\n"
            "}\n"
        )
        changed = original.replace(
            "      return Container(child: Text('old'));",
            "      return Container(color: QasesColors.goldBright, "
            "borderRadius: BorderRadius.circular(QasesRadius.small),\n"
            "        child: FittedBox(child: Row(children: const [])));",
        )
        self.project.mkdir()
        git(self.project, "init", "-q")
        target = self.project / path
        target.parent.mkdir(parents=True)
        target.write_text(original, encoding="utf-8")
        git(self.project, "add", path)
        git(self.project, "commit", "-q", "-m", "base")
        target.write_text(changed, encoding="utf-8")
        diff = git(self.project, "diff", "--no-color", "-U3")
        self.assertEqual(approval.detect_motion(diff), [])

    def test_new_dart_animation_argument_and_controller_are_detected(self) -> None:
        for line in ("    animation: _controller,", "    final controller = AnimationController(vsync: this);"):
            with self.subTest(line=line):
                diff = (
                    "diff --git a/lib/view.dart b/lib/view.dart\n"
                    "index 1111111..2222222 100644\n"
                    "--- a/lib/view.dart\n+++ b/lib/view.dart\n"
                    "@@ -1,1 +1,2 @@\n class View {\n+" + line + "\n"
                )
                findings = approval.detect_motion(diff)
                self.assertEqual([finding["effect"] for finding in findings], ["animation"])

    def test_multiline_css_animation_declaration_remains_detected(self) -> None:
        diff = (
            "diff --git a/web/app.css b/web/app.css\n"
            "index 1111111..2222222 100644\n"
            "--- a/web/app.css\n+++ b/web/app.css\n"
            "@@ -1,1 +1,3 @@\n+a {\n+  animation:\n+    spin 1s;\n+}\n"
        )
        findings = approval.detect_motion(diff)
        self.assertTrue(findings)
        self.assertTrue(all(finding["effect"] == "animation" for finding in findings))


class ThreeAndSlashCommentMotionRegressionTests(HefestoTestCase):
    def diff(self, path: str, line: str) -> str:
        return (f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n"
                f"--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,2 @@\n context\n+{line}\n")

    def test_english_three_and_the_live_sync_comment_are_static(self) -> None:
        cases = (
            ("test/board_live_sync_test.dart",
             "// real rendering time between the three independent acceptance times."),
            ("web/app.ts", "const label = 'three players';"),
            ("web/app.js", 'const label = "three independent values";'),
        )
        for path, line in cases:
            with self.subTest(path=path, line=line):
                self.assertEqual(approval.detect_motion(self.diff(path, line)), [])

    def test_slash_comments_do_not_report_animation_or_three(self) -> None:
        for path, line in (("lib/view.dart", "// AnimationController creates the transition"),
                            ("web/app.ts", "// three.js will be considered later")):
            with self.subTest(path=path):
                self.assertEqual(approval.detect_motion(self.diff(path, line)), [])

    def test_real_three_js_usage_remains_detected(self) -> None:
        cases = (
            ("web/app.js", 'import * as THREE from "three";'),
            ("web/app.js", "const controls = require('three/addons/controls/OrbitControls.js');"),
            ("web/app.ts", "const scene = new THREE.Scene();"),
            ("web/app.js", "const engine = load('three.js');"),
        )
        for path, line in cases:
            with self.subTest(path=path, line=line):
                findings = approval.detect_motion(self.diff(path, line))
                self.assertTrue(findings, line)
                self.assertEqual({finding["effect"] for finding in findings}, {"3d"})
