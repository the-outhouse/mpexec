import sys
import os

# Make src/lib importable so tests can do: from mpexec import ...
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src', 'lib'))
