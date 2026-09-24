import subprocess
import sys
import time


class forkplugin:
    url = "https://fork.example"
    name = "Fork"

    def search(self, what, cat="all"):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
        time.sleep(3600)
