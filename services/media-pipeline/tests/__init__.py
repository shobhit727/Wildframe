"""Makes this folder a test package and puts the service folder on the import path, so tests can
import ``app``."""

import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
