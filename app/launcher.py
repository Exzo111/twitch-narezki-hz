"""StreamClipper.exe — запускает окно программы из папки, где лежит exe."""
import ctypes
import os
import subprocess
import sys

root = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__)))
pyw = os.path.join(root, ".venv", "Scripts", "pythonw.exe")
gui = os.path.join(root, "app", "gui.py")
if not (os.path.exists(pyw) and os.path.exists(gui)):
    ctypes.windll.user32.MessageBoxW(0, "Не найдена установка. Запусти УСТАНОВКА.bat в папке программы.",
                                     "StreamClipper", 0x10)
    sys.exit(1)
subprocess.Popen([pyw, gui] + sys.argv[1:], cwd=root, creationflags=0x08000000)
