"""Run stdlib-only fixtures in memory. Never run a desktop adapter."""
from pathlib import Path
import base64
import subprocess
import argparse

source = """
import sys, types, unittest
for name, code in %r.items():
    mod = sys.modules[name] = types.ModuleType(name)
    mod.__file__ = name+".py"
    exec(code, mod.__dict__)
import test_bridge
suite = unittest.TestSuite(test_bridge.Tests(name) for name in unittest.defaultTestLoader.getTestCaseNames(test_bridge.Tests) if name != 'test_mcp')
sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
""" % {k:Path(k+'.py').read_text() for k in ['bridge','api','test_bridge']}
parser = argparse.ArgumentParser()
parser.add_argument("host", help="Trusted SSH host alias")
parser.add_argument("--python", default="python3", help="Trusted remote Python command")
args = parser.parse_args()
subprocess.run(["ssh", "-o", "BatchMode=yes", "--", args.host, args.python+" -IB -"],
               input=b'import base64;exec(base64.b64decode("'+base64.b64encode(source.encode())+b'"))\n',
               timeout=15, check=True)
