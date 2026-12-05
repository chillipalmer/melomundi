import csv, json, time, urllib.request, urllib.parse, os
from collections import Counter
from pathlib import Path
OUT=Path('output'); OUT.mkdir(exist_ok=True)
ENDPOINT='https://query.wikidata.org/sparql'
QUERY='''SELECT ?artist ?artistLabel ?place ?placeLabel ?countryLabel ?coord ?mb ?image ?genre ?kind WHERE {
 { SELECT DISTINCT ?artist ?place ?kind WHERE {
 VALUES ?occupation { wd:Q639669 wd:Q177220 wd:Q36834 wd:Q753110 wd:Q488205 }
 { ?artist wdt:P106 ?occupation; wdt:P19 ?place. BIND("birth" AS ?kind) }
 UNION { ?artist wdt:P31 wd:Q215380; wdt:P740 ?place. BIND("formation" AS ?kind) }
 } ORDER BY ?artist ?place ?kind LIMIT 1000 OFFSET %d }
 OPTIONAL { ?place wdt:P625 ?coord. }
 OPTIONAL { ?place wdt:P17 ?country. }
 OPTIONAL { ?artist wdt:P434 ?mb. }
 OPTIONAL { ?artist wdt:P18 ?image. }
 OPTIONAL { ?artist wdt:P136 ?genre. }
 SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}'''
def fetch(offset):
 q=urllib.parse.urlencode({'query':QUERY%offset,'format':'json'})
 for i in range(4):
  try:
   req=urllib.request.Request(ENDPOINT,data=q.encode(),headers={'User-Agent':os.getenv('AUDIT_USER_AGENT','MusicAtlasAudit/0.1 (research prototype)'), 'Accept':'application/sparql-results+json'})
   with urllib.request.urlopen(req,timeout=120) as r: return json.load(r)['results']['bindings']
  except Exception:
   if i==3: raise
   time.sleep(10*2**i)
def write(name,fields,rows):
 with (OUT/name).open('w',encoding='utf-8',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)
def main():
 artists={}; locations={}; pages=int(os.getenv('AUDIT_PAGES','5')); completed=0; error=None
 try:
  for p in range(pages):
   rows=fetch(p*1000); completed+=1
   if not rows: break
   for raw in rows:
    r={k:v['value'] for k,v in raw.items()}; a=r['artist']; key=(a,r['place'],r['kind'])
    x=artists.setdefault(a,{'artist':a,'name':r.get('artistLabel',''),'musicbrainz':set(),'images':set(),'genres':set()})
    for src,dst in [('mb','musicbrainz'),('image','images'),('genre','genres')]:
     if r.get(src): x[dst].add(r[src])
    l=locations.setdefault(key,{'artist':a,'place':r['place'],'name':r.get('placeLabel',''),'kind':r['kind'],'countries':set(),'coordinates':set()})
    for src,dst in [('countryLabel','countries'),('coord','coordinates')]:
     if r.get(src): l[dst].add(r[src])
   time.sleep(2)
 except Exception as e: error=str(e)
 def flatten(x): return {k:'; '.join(sorted(v)) if isinstance(v,set) else v for k,v in x.items()}
 write('artists.csv',['artist','name','musicbrainz','images','genres'],map(flatten,artists.values()))
 write('locations.csv',['artist','place','name','kind','countries','coordinates'],map(flatten,locations.values()))
 countries={}; places={}
 for l in locations.values():
  for c in l['countries']: countries.setdefault(c,set()).add(l['artist'])
  places.setdefault((l['place'],l['name']),set()).add(l['artist'])
 write('coverage_by_country.csv',['country','artists'],({'country':k,'artists':len(v)} for k,v in sorted(countries.items())))
 write('coverage_by_place.csv',['place','name','artists'],({'place':k[0],'name':k[1],'artists':len(v)} for k,v in sorted(places.items())))
 metrics={'artists':len(artists),'with_musicbrainz_id':sum(bool(a['musicbrainz']) for a in artists.values()),'with_image':sum(bool(a['images']) for a in artists.values()),'with_genre':sum(bool(a['genres']) for a in artists.values()),'with_coordinates':len({l['artist'] for l in locations.values() if l['coordinates']})}
 write('data_completeness.csv',['metric','count'],({'metric':k,'count':v} for k,v in metrics.items()))
 (OUT/'audit_report.md').write_text('# Pilot audit\n\n'+f'Pages completed: {completed}/{pages}. Error: {error or "none"}.\n\n'+'\n'.join(f'- {k}: {v}' for k,v in metrics.items())+'\n\nNon-random sample of located artists only; not global coverage. Coordinates do not establish precision. No MusicBrainz records queried directly.\n')
 if error: raise SystemExit(error)
if __name__=='__main__': main()
