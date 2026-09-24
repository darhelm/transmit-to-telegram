import os
import sys

from novaprinter import prettyPrinter


class noisyplugin:
    url = "https://noisy.example"
    name = "Noisy"

    def search(self, what, cat="all"):
        print("DEBUG row:", {"a": 1})  # like solidtorrents: debug print before results
        sys.stderr.write("warning " * 250_000)  # ~2 MB of stderr noise
        sys.stderr.flush()
        (os.path.join(os.environ["HOME"], ".local", "share"))
        os.mkdir(os.path.join(os.environ["HOME"], ".local", "share", "plugin_data"))  # no parents
        with open("/proc/self/oom_score_adj") if os.path.exists("/proc/self/oom_score_adj") \
                else open(os.devnull) as fh:
            oom = fh.read().strip() or "n/a"
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "2" * 40, "name": f"ok {oom}",
                       "size": 1, "seeds": 1, "leech": 0, "engine_url": self.url})
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "3" * 40, "name": "inf",
                       "size": float("inf"), "seeds": float("nan"), "leech": 0,
                       "engine_url": self.url, "pub_date": 10 ** 30})
