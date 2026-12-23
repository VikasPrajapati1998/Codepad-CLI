"""Lets "python -m codepad" start Codepad-CLI, also before the codepad command is on Path."""
import sys

from .main import main

sys.exit(main())
