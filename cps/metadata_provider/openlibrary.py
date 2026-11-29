"""Open Library work/edition metadata. GPL-3.0-or-later."""
import re
from cps.services.Metadata import Metadata, MetaRecord, MetaSourceInfo
from cps.metadata_network import json_request
from cps.douban_policy import isbn13


class OpenLibrary(Metadata):
    __name__ = "Open Library"
    __id__ = "openlibrary"
    DESCRIPTION = "Open Library"
    META_URL = "https://openlibrary.org/"

    def search(self, query, generic_cover="", locale="en"):
        self.last_error = ""
        try:
            isbn = isbn13(query)
            if isbn:
                data = json_request(self.META_URL + "isbn/" + isbn + ".json")
                if not data:
                    return []
                names = []
                for author in data.get("authors", [])[:5]:
                    key = author.get("key", "")
                    if re.fullmatch(r"/authors/OL[0-9]+A", key):
                        names.append(json_request(self.META_URL.rstrip("/") + key + ".json").get("name", ""))
                record = MetaRecord(data.get("key", isbn), data.get("title", ""), names,
                                    self.META_URL.rstrip("/") + data.get("key", ""),
                                    MetaSourceInfo(self.__id__, self.DESCRIPTION, self.META_URL))
                record.identifiers = {"isbn": isbn, "openlibrary": data.get("key", "").split("/")[-1]}
                record.publisher = next(iter(data.get("publishers", [])), "")
                # Do not turn first publication year of a work into an edition date.
                record.publishedDate = self.clean_date(data.get("publish_date", ""))
                covers = data.get("covers", [])
                record.cover = self.cover_url(covers[0]) if covers and covers[0] > 0 else ""
                record.tags = data.get("subjects", [])[:12]
                description = data.get("description", "")
                record.description = description.get("value", "") if isinstance(description, dict) else description
                record._work_key = next((w.get("key") for w in data.get("works", []) if w.get("key")), "")
                return [record]
            data = json_request(self.META_URL + "search.json", {
                "title": query, "limit": 8,
                "fields": "key,title,author_name,cover_i,subject,language"})
            records = []
            for item in data.get("docs", []):
                key = item.get("key", "")
                if not re.fullmatch(r"/works/OL[0-9]+W", key):
                    continue
                record = MetaRecord(key, item.get("title", ""), item.get("author_name", []),
                                    self.META_URL.rstrip("/") + key,
                                    MetaSourceInfo(self.__id__, self.DESCRIPTION, self.META_URL))
                record.cover = self.cover_url(item.get("cover_i"))
                record.tags = item.get("subject", [])[:12]
                record._work_key = key
                records.append(record)
            return records
        except Exception as error:
            self.last_error = str(error)
            return []

    def enrich(self, record, with_authors=False):
        key = getattr(record, "_work_key", "")
        if key and re.fullmatch(r"/works/OL[0-9]+W", key):
            try:
                work = json_request(self.META_URL.rstrip("/") + key + ".json")
                description = work.get("description", "")
                record.description = record.description or (description.get("value", "") if isinstance(description, dict) else description)
                record.tags = record.tags or work.get("subjects", [])[:12]
                if with_authors:
                    names, aliases = [], []
                    for item in work.get("authors", [])[:5]:
                        author_key = item.get("author", item).get("key", "")
                        if re.fullmatch(r"/authors/OL[0-9]+A", author_key):
                            author = json_request(self.META_URL.rstrip("/") + author_key + ".json")
                            if author.get("name"):
                                names.append(author["name"])
                                aliases.append(author["name"])
                                aliases.extend(a for a in author.get("alternate_names", [])[:30] if isinstance(a, str))
                    if names:
                        record.authors = names
                        record._author_aliases = aliases
            except Exception as error:
                self.last_error = str(error)
        return record

    @staticmethod
    def cover_url(value):
        return "https://covers.openlibrary.org/b/id/{}-L.jpg?default=false".format(value) if value and int(value) > 0 else ""

    @staticmethod
    def clean_date(value):
        from datetime import datetime
        for fmt in ("%Y-%m-%d", "%Y", "%B %d, %Y", "%B %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
            except ValueError:
                pass
        return ""
