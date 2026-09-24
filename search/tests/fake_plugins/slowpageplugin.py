import time

from novaprinter import prettyPrinter


class slowpageplugin:
    url = "https://slow.example"
    name = "SlowPages"

    def search(self, what, cat="all"):
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "f" * 40, "name": "page 1 hit",
                       "size": 1, "seeds": 1, "leech": 0, "engine_url": self.url})
        time.sleep(3600)  # keeps "paging" far past the time limit
