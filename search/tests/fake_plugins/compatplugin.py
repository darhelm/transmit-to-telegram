from helpers import headers, retrieve_url  # noqa: F401  (older plugins import headers)
from novaprinter import SearchResults, prettyPrinter  # newer plugins import SearchResults


class compatplugin:
    url = "https://compat.example"
    name = "Compat"

    def search(self, what, cat="all"):
        result: SearchResults = {"link": "magnet:?xt=urn:btih:" + "9" * 40, "name": "ok",
                                 "size": 1, "seeds": 1, "leech": 0, "engine_url": self.url}
        assert isinstance(headers, dict)
        prettyPrinter(result)
