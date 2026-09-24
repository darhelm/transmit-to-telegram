import os
import tempfile


class bigdlplugin:
    url = "https://bigdl.example"
    name = "BigDl"

    def search(self, what, cat="all"):
        pass

    def download_torrent(self, info):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"d4:infod4:name1:x6:pieces" + str(1_200_000).encode() + b":"
                     + b"\0" * 1_200_000 + b"ee")
        print(path + " " + info)
