from __future__ import annotations

import json
import tomllib
import unittest
from pathlib import Path

from vibe_monitor import __version__


ROOT = Path(__file__).resolve().parents[1]


class PackagingStaticTests(unittest.TestCase):
    def test_python_debian_and_manpage_versions_match(self) -> None:
        project = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        version = project["project"]["version"]
        changelog = (ROOT / "debian" / "changelog").read_text(encoding="utf-8")
        manpage = (ROOT / "debian" / "vibe-monitor.1").read_text(encoding="utf-8")

        self.assertEqual("0.36.2", version)
        self.assertEqual(version, __version__)
        self.assertTrue(changelog.startswith(f"vibe-monitor ({version}) "))
        self.assertIn(f'"vibe-monitor {version}"', manpage.splitlines()[0])

    def test_debian_control_has_source_and_binary_paragraphs(self) -> None:
        paragraphs = [
            paragraph
            for paragraph in (ROOT / "debian" / "control").read_text(encoding="utf-8").split("\n\n")
            if paragraph.strip()
        ]
        self.assertGreaterEqual(len(paragraphs), 2)
        self.assertTrue(paragraphs[0].startswith("Source: vibe-monitor"))
        self.assertTrue(paragraphs[1].startswith("Package: vibe-monitor"))

    def test_release_scripts_use_lf_and_have_shebangs(self) -> None:
        for relative in ("debian/rules", "debian/tests/smoke"):
            with self.subTest(relative=relative):
                content = (ROOT / relative).read_bytes()
                self.assertTrue(content.startswith(b"#!"))
                self.assertNotIn(b"\r\n", content)

    def test_hook_examples_are_valid_json(self) -> None:
        for path in (ROOT / "examples" / "hooks").glob("*.json"):
            with self.subTest(path=path.name):
                self.assertIsInstance(json.loads(path.read_text(encoding="utf-8")), dict)

    def test_runtime_packages_cover_source_install(self) -> None:
        packages = (ROOT / "packaging" / "ubuntu-packages.txt").read_text(encoding="utf-8")
        self.assertIn("python3-venv", packages)
        self.assertIn("libnotify-bin", packages)
        self.assertIn("python3-ruamel.yaml", packages)
        self.assertIn("python3-websockets", packages)
        self.assertIn("python3-httpx", packages)
        self.assertIn("python3-markdown-it", packages)
        self.assertIn("gnome-shell-extension-appindicator", packages)

        control = (ROOT / "debian" / "control").read_text(encoding="utf-8")
        self.assertIn("python3-ruamel.yaml", control)
        self.assertIn("python3-websockets", control)
        self.assertIn("python3-httpx", control)
        self.assertIn("python3-markdown-it", control)

    def test_vendored_feishu_sdk_keeps_upstream_licenses(self) -> None:
        sdk = ROOT / "src" / "lark_channel" / "core" / "const.py"
        license_file = ROOT / "vendor" / "lark-channel-sdk" / "LICENSE"
        notices = ROOT / "vendor" / "lark-channel-sdk" / "THIRD_PARTY_NOTICES.md"

        self.assertIn('VERSION = "1.2.0"', sdk.read_text(encoding="utf-8"))
        self.assertTrue(license_file.is_file())
        self.assertIn("Protocol Buffers", notices.read_text(encoding="utf-8"))

    def test_vendored_feishu_sdk_supports_debian_crypto_namespace(self) -> None:
        from lark_channel.core.utils.decryptor import AESCipher

        self.assertEqual(32, len(AESCipher("test-key").digest))

    def test_visible_desktop_launcher_starts_user_services(self) -> None:
        launcher = (
            ROOT / "packaging" / "applications" / "vibe-monitor.desktop"
        ).read_text(encoding="utf-8")
        install = (ROOT / "debian" / "vibe-monitor.install").read_text(
            encoding="utf-8"
        )

        self.assertIn("Exec=/usr/bin/vibe-monitor start", launcher)
        self.assertIn("Exec=/usr/bin/vibe-monitor settings", launcher)
        self.assertIn("Actions=Settings;", launcher)
        self.assertNotIn("NoDisplay=true", launcher)
        self.assertIn("packaging/applications/vibe-monitor.desktop", install)
        self.assertIn(
            "src/vibe_monitor/assets/vibe-monitor-*.svg "
            "usr/share/icons/hicolor/scalable/apps/",
            install,
        )


if __name__ == "__main__":
    unittest.main()
