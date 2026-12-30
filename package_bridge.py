"""Build a source distribution without local settings, caches or task data."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

FILES = """
AGENTS.md README.md lan.py api.py bridge.py gateway.py gemini_driver.py install.py
package_bridge.py requirements.txt check_hosts.py test_bridge.py test_gateway.py
skills/gemini-bridge/SKILL.md vendor/geminidock/LICENSE vendor/geminidock/SOURCE
vendor/geminidock/gemini-app-run vendor/geminidock/ax_helper.swift vendor/geminidock/run_status.py
""".split()

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    with ZipFile(root/"gemini-bridge.zip", "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            path = root/name
            if path.resolve() != path:
                raise ValueError(name)
            archive.write(path, "gemini-bridge/"+name)
