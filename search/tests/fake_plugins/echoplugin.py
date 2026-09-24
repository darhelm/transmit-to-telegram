import os

from novaprinter import prettyPrinter


class echoplugin:
    url = "https://echo.example"
    name = "Echo"

    def search(self, what, cat="all"):
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "b" * 40, "name": what, "size": 1,
                       "seeds": 1, "leech": 1, "engine_url": self.url,
                       "desc_link": "https://echo.example/" + str(len(os.environ))})
