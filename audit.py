
import urllib.request
import json

print("MELOMUNDI CONNECTIVITY TEST", flush=True)

url = "https://musicbrainz.org/ws/2/artist?query=country:AR&limit=5&fmt=json"

print(f"Requesting: {url}", flush=True)

request = urllib.request.Request(
    url,
    headers={
        "User-Agent": "Melomundi/0.3 (https://github.com/chillipalmer/melomundi)",
        "Accept": "application/json"
    }
)

with urllib.request.urlopen(request, timeout=30) as response:
    data = json.load(response)
    print("HTTP status:", response.status)
    for artist in data.get("artists", []):
        print(artist["name"], artist.get("begin-area"))
        
