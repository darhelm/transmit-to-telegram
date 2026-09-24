import time

from novaprinter import prettyPrinter


class pagerplugin:
    url = "https://pager.example"
    name = "Pager"

    def search(self, what, cat="all"):
        n = 0
        while True:  # like plugins that fetch every result page
            for _ in range(75):
                n += 1
                prettyPrinter({"link": "magnet:?xt=urn:btih:" + f"{n:040x}", "name": f"r{n}",
                               "size": 1, "seeds": 1, "leech": 0, "engine_url": self.url})
            time.sleep(0.2)
