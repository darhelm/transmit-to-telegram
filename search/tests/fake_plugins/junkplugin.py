from novaprinter import prettyPrinter


class junkplugin:
    url = "https://junk.example"
    name = "Junk"

    def search(self, what, cat="all"):
        print("debug: starting search")
        print("{not json")
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "c" * 40, "name": "ok", "size": 1,
                       "seeds": 1, "leech": 1, "engine_url": self.url})
        raise RuntimeError("boom after one result")
