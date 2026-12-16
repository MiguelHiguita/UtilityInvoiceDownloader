import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(os.path.abspath(sys.executable)).parent
else:
    APP_DIR = Path(os.path.abspath(__file__)).parent
    SRC_DIR = APP_DIR / "src"
    sys.path.insert(0, str(SRC_DIR))
os.chdir(APP_DIR)

from main import main

main()
