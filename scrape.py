"""Scrape every Bellhaven community from the operator website.

Pulls the /communities index, follows each community page, and extracts
name, street, city, state, zip, care offerings, administrator and phone.
Output: locations.json
"""
import json
import re
import urllib.request
from html.parser import HTMLParser

BASE = "https://analyst-assessment-production.up.railway.app"


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.links = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "a":
            for k, v in attrs:
                if k == "href":
                    self.links.append(v)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            t = data.strip()
            if t:
                self.parts.append(t)


def fetch(path):
    with urllib.request.urlopen(BASE + path) as r:
        return r.read().decode("utf-8", "replace")


def parse_community(path):
    p = TextExtractor()
    p.feed(fetch(path))
    lines = p.parts
    loc = {"source_url": BASE + path, "slug": path.rsplit("/", 1)[-1]}

    # Name: the page <title> pattern "X — Bellhaven Senior Living", and an H1.
    # The first occurrence of the community name appears right after nav items.
    # More robust: find the line following "About Us" nav entry.
    name = None
    for i, l in enumerate(lines):
        if l == "About Us" and i + 1 < len(lines):
            name = lines[i + 1]
            break
    loc["name"] = name

    def after(label):
        for i, l in enumerate(lines):
            if l == label and i + 1 < len(lines):
                return lines[i + 1]
        return ""

    addr = after("Address")
    m = re.match(r"^(.*?)\s+([A-Za-z .'-]+),\s*([A-Z]{2})\s+(\d{5})$", addr)
    if m:
        loc["street"], loc["city"], loc["state"], loc["zip"] = (
            m.group(1).strip(), m.group(2).strip(), m.group(3), m.group(4))
    else:  # address may be split across lines: street / "City, ST ZIP"
        loc["street"] = addr
        loc["city"] = loc["state"] = loc["zip"] = ""
        for i, l in enumerate(lines):
            mm = re.match(r"^([A-Za-z .'-]+),\s*([A-Z]{2})\s+(\d{5})$", l)
            if mm:
                loc["city"], loc["state"], loc["zip"] = mm.group(1), mm.group(2), mm.group(3)
                break

    care = after("Care Offerings")
    loc["care_offerings"] = [c.strip() for c in re.split(r"[,·•|]", care) if c.strip()]
    loc["administrator"] = after("Administrator")
    loc["phone"] = after("Phone")
    return loc


def main():
    p = TextExtractor()
    p.feed(fetch("/communities"))
    paths = sorted({l for l in p.links if l.startswith("/communities/")})
    locations = [parse_community(path) for path in paths]
    json.dump(locations, open("locations.json", "w"), indent=1)
    print(f"scraped {len(locations)} communities")
    for loc in locations:
        print(f"  {loc['name']} | {loc['street']}, {loc['city']}, {loc['state']} {loc['zip']} | {loc['care_offerings']}")


if __name__ == "__main__":
    main()
