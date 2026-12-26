"""Structural checks for the persistent Hefesto 3.0 baseline documents."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "docs" / "program"

EXPECTED_REPOSITORIES = {
    "dishanagalawatta/phone-mcp",
    "anonyme-afk/Universal-Device-MCP",
    "ashlarforge/iotforge",
    "Dogmans/ai-iot-hub",
    "NordicSemiconductor/Android-BLE-Library",
    "nphil/BlueShark",
    "hbldh/bleak",
    "es617/ble-agent-gateway",
    "jmdns/jmdns",
    "python-zeroconf/python-zeroconf",
    "wireshark/wireshark",
    "MuntashirAkon/libadb-android",
    "mik3y/usb-serial-for-android",
    "MuntashirAkon/AppManager",
    "skylot/jadx",
    "iBotPeaches/Apktool",
    "NationalSecurityAgency/ghidra",
    "ReFirmLabs/binwalk",
    "MobSF/Mobile-Security-Framework-MobSF",
    "APKLab/APKLab",
    "home-assistant/core",
    "esphome/esphome",
    "arendst/Tasmota",
    "project-chip/connectedhomeip",
    "eclipse-mosquitto/mosquitto",
    "platformio/platformio-core",
    "OpenOSINT/OpenOSINT",
    "smicallef/spiderfoot",
    "exiftool/exiftool",
    "FFmpeg/FFmpeg",
    "opencv/opencv",
    "maplibre/maplibre-native",
    "OSGeo/gdal",
    "sleuthkit/autopsy",
    "volatilityfoundation/volatility3",
    "chaquo/chaquopy",
    "termux/termux-app",
    "MGarcia3849/Hefesto",
    "NousResearch/hermes-agent",
}

REGRESSION_CATEGORIES = (
    "PC solo: suite previa y nuevas capacidades verificadas",
    "Móvil solo: proveedor nube real y acciones básicas sin ordenador; reconexión; denegación de permiso; recuperación de estado",
    "Cooperación: descubrimiento de nodo autorizado, delegación de tarea pesada de laboratorio, retorno de resultado verificado, cancelación",
    "Independientes: trabajos separados a la vez, sin mezcla de memoria ni estado; gestionar límites de cuenta",
    "Desconexión: pérdida de red antes/durante/después de un trabajo, lease expirado, duplicado, resultado tardío, reinicio de ambos nodos; sin repetir efectos",
    "Seguridad: nodo desconocido no ejecuta nada, certificado revocado, scopes insuficientes, archivo hostil aislado, intentos de prompt injection, segregación profesional",
    "Dispositivos: emulador y al menos un BLE/IoT de laboratorio propio; simulación de radio Android; ninguna actualización real crítica sin autorización y compatibilidad",
    "UX: accesibilidad, claro/oscuro, permisos, estado visible, batería/temperatura, cancelación",
    "Distribución: APK instalable y firmada mediante proceso controlado, documentación, migración reversible y matriz de compatibilidad Core/Connect/App",
)


class ProgramBaselineDocsTests(unittest.TestCase):
    def read_doc(self, name: str) -> str:
        path = PROGRAM / name
        self.assertTrue(path.is_file(), f"falta {path.relative_to(ROOT)}")
        return path.read_text(encoding="utf-8-sig")

    def test_required_documents_and_master_tracker(self) -> None:
        for name in (
            "BASELINE_AUDIT.md",
            "CANDIDATES_CATALOG.md",
            "ADRS.md",
            "REGRESSION_MATRIX.md",
            "MASTER_PROGRESS.md",
        ):
            self.read_doc(name)

        tracker = self.read_doc("MASTER_PROGRESS.md")
        for marker in ("MGarcia3849/Hefesto", "MGarcia3849/Prometeo", "TASK-7301"):
            self.assertIn(marker, tracker)
        for phase in range(73, 89):
            self.assertIn(f"| {phase} |", tracker)

    def test_catalog_has_exactly_the_39_structured_candidates(self) -> None:
        catalog = self.read_doc("CANDIDATES_CATALOG.md")
        entries = re.findall(r"^## \d+\. ([^\s]+)$", catalog, flags=re.MULTILINE)
        self.assertEqual(len(entries), 39)
        self.assertEqual(set(entries), EXPECTED_REPOSITORIES)
        self.assertEqual(len(set(entries)), 39)
        self.assertEqual(catalog.count("- **Área:**"), 39)
        self.assertEqual(catalog.count("- **Propietario:**"), 39)
        self.assertEqual(catalog.count("- **Estrellas (corte):**"), 39)
        self.assertEqual(catalog.count("- **Lenguaje principal:**"), 39)
        self.assertEqual(catalog.count("- **Último push (corte):**"), 39)
        self.assertEqual(catalog.count("- **Licencia SPDX verificada:**"), 39)
        self.assertEqual(catalog.count("- **Análisis:**"), 39)
        for verdict in ("integrar", "adaptar", "usar como referencia", "descartar"):
            self.assertIn(f"**{verdict}**", catalog)
        for license_id in ("LGPL-2.1-or-later", "GPL-3.0", "EPL-2.0 OR BSD-3-Clause", "Volatility Software License 1.0"):
            self.assertIn(license_id, catalog)

    def test_five_architecture_decisions_are_present(self) -> None:
        adrs = self.read_doc("ADRS.md")
        for index in range(1, 6):
            self.assertRegex(adrs, rf"ADR-0{index}\s+[—-]")
        for marker in ("SemVer", "Chaquopy", "mTLS", "mDNS/NSD", "Modo Profesional", "proyecto piloto"):
            self.assertIn(marker, adrs)

    def test_all_nine_regression_categories_are_present(self) -> None:
        matrix = self.read_doc("REGRESSION_MATRIX.md")
        for category in REGRESSION_CATEGORIES:
            self.assertIn(category, matrix)
        self.assertIn("tests/test_evidence.py", matrix)
        self.assertIn("verify determinista", matrix)
        self.assertIn("independiente de Hefesto", matrix)

    def test_program_docs_contain_no_secret_or_token_patterns(self) -> None:
        patterns = (
            r"gh[pousr]_[A-Za-z0-9]{20,}",
            r"github_pat_[A-Za-z0-9_]{20,}",
            r"sk-[A-Za-z0-9_-]{20,}",
            r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{20,}",
            r"(?i)(?:api[_ -]?key|access[_ -]?token|client[_ -]?secret)\s*[:=]\s*[^\s`]{12,}",
        )
        for path in sorted(PROGRAM.glob("*.md")):
            content = path.read_text(encoding="utf-8-sig")
            for pattern in patterns:
                self.assertIsNone(re.search(pattern, content), f"posible secreto/token en {path.name}")


if __name__ == "__main__":
    unittest.main()
