from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from vibe_monitor import __version__
from vibe_monitor.codex_usage import UsageProgress


ROOT = Path(__file__).resolve().parents[1]
QUOTA_EXTENSION = ROOT / "packaging" / "gnome-shell" / "vibe-monitor-quotas@vibe-monitor.local"


class PackagingStaticTests(unittest.TestCase):
    def test_quota_extension_is_shipped_with_its_shell_metadata(self) -> None:
        metadata = json.loads((QUOTA_EXTENSION / "metadata.json").read_text())
        self.assertEqual(QUOTA_EXTENSION.name, metadata["uuid"])
        self.assertIn("50", metadata["shell-version"])
        self.assertGreaterEqual(metadata["version"], 6)
        install = (ROOT / "debian" / "vibe-monitor.install").read_text()
        self.assertIn(f"{QUOTA_EXTENSION.relative_to(ROOT)}/* usr/share/gnome-shell/extensions/{QUOTA_EXTENSION.name}/", install)
        for asset in ("extension.js", "progress.js", "stylesheet.css"):
            self.assertTrue((QUOTA_EXTENSION / asset).is_file())

    @unittest.skipUnless(shutil.which("gjs"), "GNOME JavaScript runtime unavailable")
    def test_quota_extension_understands_menu_labels_and_keeps_warnings(self) -> None:
        summary = UsageProgress(45, 40).summary(compact=True)
        rows = [
            f"主力 · Plus · 5h {summary}",
            f"工作 · Ultra 20x · 5h {UsageProgress(72, 40.1).summary(compact=True, week='38.5%')}",
            f"账户 1 · Pro 200 · 每周 {UsageProgress(100, None).summary(compact=True)}",
            f"第三方模型 · 每周 · {UsageProgress(0, 100).summary()}",
            f"5 小时 · {UsageProgress(82.25, 0).summary()}",
            f"主力 · Plus · 5h {UsageProgress(45, 40).summary(compact=True, legacy_layout=True)}",
            f"第三方模型 · 每周 · {UsageProgress(0, 100).summary(legacy_layout=True)}",
            "工作 · Ultra 20x\n5h 预计 40% · 已用 28% · 余 72%\n每周 预计 50% · 已用 62% · 余 38%",
            "Gemini Ultra 5x\n5h 暂不可用\n每周 预计 — · 已用 0% · 余 100%",
            "Gemini Ultra\n5h 预计 0% · 已用 100% · 余 0%\n每周 额度未知",
            "Gemini Ultra\n5h 额度未知\n每周 额度未知",
            "Gemini Ultra\n5h 预计 40% · 已用 28% · 余 72%\n每周 预计 50% · 已用 62% · 余 72%",
            "Gemini Ultra\n5h 预计 40% · 已用 28% · 余 72%\n每周 数据过期",
            "立即刷新", "额度未知", "登录中…", "5小时 未知 · 1周 未知",
            f"账户 1 · Plus · 5h {summary} · 重复登录",
            f"账户 1 · Plus · 5h {summary} / 每周 {summary}",
            f"账户 1 · Plus · 5h {UsageProgress(45, 40).summary(compact=True, week='101%')}",
            "5 小时 · 剩余 10%\n预计已用 50% · 实际已用 10%",
            "账户 · Pro 100 · 每周 余 45%\n预计已用 110% · 实际已用 55%",
            "账户 · Pro 500 · 每周 余 45%\n预计已用 40% · 实际已用 55%\n额度未知",
        ]
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "check.js"
            module = (QUOTA_EXTENSION / "progress.js").as_uri()
            script.write_text(f'import {{isVibeIndicator, parseProgress}} from "{module}";\n'
                              'const role = "appindicator-:1.27@/org/ayatana/NotificationItem/vibe_monitor";\n'
                              'if (!isVibeIndicator(role, null) || !isVibeIndicator(role, "vibe-monitor") ||\n'
                              '    isVibeIndicator(role, "other") || isVibeIndicator(role + "_other", null) ||\n'
                              '    isVibeIndicator("other", "vibe-monitor")) throw Error("indicator matching");\n'
                              'print(JSON.stringify(ARGV.map(parseProgress)));\n')
            parsed = json.loads(subprocess.check_output(["gjs", "-m", str(script), *rows], text=True))
        self.assertEqual({"title": "主力 · Plus", "period": "5h", "expected": 40, "used": 55,
                          "remaining": 45}, parsed[0])
        self.assertEqual(("38.5%", 40.1, 28), (parsed[1]["week"], parsed[1]["expected"], parsed[1]["used"]))
        self.assertEqual(("每周", None, 0), (parsed[2]["period"], parsed[2]["expected"], parsed[2]["used"]))
        self.assertEqual(("第三方模型 · 每周", 100), (parsed[3]["title"], parsed[3]["used"]))
        self.assertEqual((0, 17.75), (parsed[4]["expected"], parsed[4]["used"]))
        self.assertEqual(parsed[0], parsed[5])
        self.assertEqual(parsed[3], parsed[6])
        self.assertEqual("工作 · Ultra 20x", parsed[7]["title"])
        self.assertEqual([{"period": "5h", "expected": 40, "used": 28, "remaining": 72},
                          {"period": "每周", "expected": 50, "used": 62, "remaining": 38}],
                         parsed[7]["windows"])
        self.assertEqual("暂不可用", parsed[8]["windows"][0]["message"])
        self.assertIsNone(parsed[8]["windows"][1]["expected"])
        self.assertEqual(0, parsed[9]["windows"][0]["remaining"])
        self.assertEqual("额度未知", parsed[9]["windows"][1]["message"])
        self.assertEqual([None] * (len(rows) - 10), parsed[10:])

    def test_python_debian_and_manpage_versions_match(self) -> None:
        project = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        version = project["project"]["version"]
        changelog = (ROOT / "debian" / "changelog").read_text(encoding="utf-8")
        manpage = (ROOT / "debian" / "vibe-monitor.1").read_text(encoding="utf-8")

        self.assertEqual("0.46.0", version)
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
