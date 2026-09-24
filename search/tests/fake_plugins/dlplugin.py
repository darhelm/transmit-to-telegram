import os
import tempfile


class dlplugin:
    url = "https://dl.example"
    name = "Dl"

    def search(self, what, cat="all"):
        pass

    def download_torrent(self, info):
        if info.startswith("magnet:"):
            print(info + " " + info)
            return
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"d4:infod4:name1:xee")
        print(path + " " + info)
