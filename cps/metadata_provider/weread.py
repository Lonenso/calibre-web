"""Public WeRead catalogue metadata; no account or reading-content access."""
import re
from cps.services.Metadata import Metadata, MetaRecord, MetaSourceInfo
from cps.metadata_network import json_request
from cps.douban_policy import isbn13


class WeRead(Metadata):
    __name__ = "微信读书"
    __id__ = "weread"
    DESCRIPTION = "微信读书公开书目"
    META_URL = "https://weread.qq.com/"

    def search(self, query, generic_cover="", locale="zh"):
        self.last_error = ""
        try:
            data = json_request(self.META_URL + "web/search/global", {"keyword": query})
            if data.get("errCode") or data.get("errcode"):
                raise ValueError("WeRead catalogue is unavailable")
            records = []
            for item in data.get("books", [])[:20]:
                info = item.get("bookInfo", item)
                if not info.get("title"):
                    continue
                author = re.split(r"著\s|主编|编著", info.get("author", ""))[0].strip().rstrip("著")
                authors = [a.strip() for a in re.split(r"[;；、]|\s*&\s*", author) if a.strip()]
                record = MetaRecord(info["bookId"], info["title"], authors,
                                    info.get("deepLink", self.META_URL),
                                    MetaSourceInfo(self.__id__, self.DESCRIPTION, self.META_URL))
                record.cover = info.get("cover", "")
                record.description = info.get("intro", "")
                record.publisher = info.get("publisher", "")
                record.identifiers = {"weread": str(info["bookId"])}
                if isbn13(info.get("isbn")):
                    record.identifiers["isbn"] = isbn13(info["isbn"])
                records.append(record)
            return records
        except Exception as error:
            self.last_error = str(error)
            return []
