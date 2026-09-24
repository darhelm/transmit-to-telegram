import os


class bombplugin:
    url = "https://bomb.example"
    name = "Bomb"

    def search(self, what, cat="all"):
        chunk = b"x" * 65536 + b"\n"
        while True:  # writes to fd 1 directly, bypassing the print() redirect
            os.write(1, chunk)
