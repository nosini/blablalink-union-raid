# SPDX-License-Identifier: AGPL-3.0-or-later

"""The container files must keep the writable paths and quiet bytecode."""

from pathlib import Path
import unittest

ROOT = Path(__file__).parent.parent


class PackagingTest(unittest.TestCase):
    def read(self, name):
        return (ROOT / name).read_text()

    def test_the_api_has_a_writable_tmp_and_the_card_font(self):
        compose = self.read("deploy/compose.yaml")
        self.assertIn("/tmp:noexec,nosuid,nodev", compose)
        self.assertIn("RAID_CARD_FONT: ${RAID_CARD_FONT}", compose)

    def test_both_images_skip_bytecode_files(self):
        for name in ("Dockerfile.server", "Dockerfile.bot"):
            with self.subTest(name=name):
                self.assertIn("PYTHONDONTWRITEBYTECODE=1", self.read(name))

    def test_pip_installs_only_hashed_requirements(self):
        bot = self.read("bot/requirements.txt")
        self.assertIn("--hash=sha256:", bot)
        self.assertNotIn("Pillow", bot)
        server = self.read("requirements-server.txt")
        self.assertIn("Pillow==13.0.0", server)
        self.assertIn("--hash=sha256:", server)
        for name in ("Dockerfile.server", "Dockerfile.bot"):
            with self.subTest(name=name):
                self.assertIn("--require-hashes", self.read(name))


if __name__ == "__main__":
    unittest.main()
