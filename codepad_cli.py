"""Codepad-CLI. Start it with codepad.bat, or: python codepad_cli.py [folder] [message]"""
import os
import sys

if os.environ.pop("CODEPAD_BAT", None):      # codepad.bat set this only to find Python
    os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
if sys.version_info < (3, 9):
    sys.exit("Codepad-CLI needs Python 3.9 or later.")

from codepad.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
