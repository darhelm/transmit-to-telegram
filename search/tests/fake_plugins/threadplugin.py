import threading

from novaprinter import prettyPrinter


class threadplugin:
    url = "https://thread.example"
    name = "Threads"

    def search(self, what, cat="all"):
        import requests  # noqa: F401  (like real plugins: heavy imports, then a thread pool)

        done = []
        threads = [threading.Thread(target=lambda: done.append(bytearray(1 << 16)))
                   for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "1" * 40, "name": f"threads {len(done)}",
                       "size": 1, "seeds": 1, "leech": 0, "engine_url": self.url})
