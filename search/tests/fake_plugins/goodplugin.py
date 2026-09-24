from novaprinter import prettyPrinter


class goodplugin:
    url = "https://good.example"
    name = "Good"
    supported_categories = {"all": "0", "anime": "1"}

    def search(self, what, cat="all"):
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "a" * 40, "name": "Result " + what,
                       "size": "1 GB", "seeds": 3, "leech": 1, "engine_url": self.url,
                       "desc_link": self.url + "/1", "pub_date": 1700000000})
        prettyPrinter({"link": "https://good.example/2.torrent", "name": cat,
                       "size": 10, "seeds": 1, "leech": 0, "engine_url": self.url})
