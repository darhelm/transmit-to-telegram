import sys


class bombplugin:
    url = "https://bomb.example"
    name = "Bomb"

    def search(self, what, cat="all"):
        chunk = "x" * 65536 + "\n"
        while True:
            sys.stdout.write(chunk)
