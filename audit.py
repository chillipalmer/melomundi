import csv, json, time, urllib.request, urllib.parse, urllib.error, os
from pathlib import Path
from collections import Counter
OUT=Path('output'); OUT.mkdir(exist_ok=True)
COUNTRIES=os.getenv('AUDIT_COUNTRIES','AR,BR,ML,SN,IR,IN,ID,DE,AT,GB,US,CU,UY').split(',')
LIMIT=int(os.getenv('AUDIT_LIMIT','100'))
UA='MelomundiAudit/0.2 (https://github.com/chillipalmer/melomundi)'
def fetch(path,params):
    url='https://musicbrainz.org/ws/2/'+path+'?'+urllib.parse.urlencode(dict(params,fmt='json'))
    for attempt in range(4):
        time.sleep(1.2)
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':UA,'Accept':'application/json'}),timeout=45) as r:
                return json.load(r)
        except (OSError,ValueError) as e:
            if isinstance(e,urllib.error.HTTPError) and e.code not in (429,500,502,503,504): raise
            if attempt==3: raise
            time.sleep(5*2**attempt)
def write(name,fields,rows):
    tmp=OUT/(name+'.tmp')
    with tmp.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)
    tmp.replace(OUT/name)
def main():
    artists={}; locations={}; coverage=[]; errors=[]
    def save():
        write('artists.csv',['id','name','type','country','begin','end'],artists.values())
        write('locations.csv',['artist_id','area_id','name','relationship','type'],locations.values())
        write('coverage_by_country.csv',['country','sample','with_begin_area','with_main_area','search_total'],coverage)
        metrics={'unique_artists':len(artists),'with_begin_area':len({k[0] for k in locations if k[1]=='begin_area'}),'with_main_area':len({k[0] for k in locations if k[1]=='area'})}
        write('data_completeness.csv',['metric','count'],[{'metric':k,'count':v} for k,v in metrics.items()])
        (OUT/'audit_report.md').write_text('# Melomundi pilot v0.2\n\n'+ '\n'.join(f'- {k}: {v}' for k,v in metrics.items())+'\n\nErrors: '+('; '.join(errors) or 'none')+'\n\nSearch-ranked country samples, not random or globally representative. Country is association, not birthplace. Area type may be missing. Coordinates, images and Wikidata overlap are not measured in this pass.\n',encoding='utf-8')
    for country in COUNTRIES:
        country=country.strip().upper()
        try:
            data=fetch('artist',{'query':'country:'+country,'limit':min(100,LIMIT),'offset':0})
            (OUT/f'raw-{country}.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            rows=data.get('artists',[])
            for a in rows:
                aid=a['id']; life=a.get('life-span') or {}; artists[aid]={'id':aid,'name':a.get('name',''),'type':a.get('type',''),'country':a.get('country',''),'begin':life.get('begin',''),'end':life.get('end','')}
                for field,kind in [('begin-area','begin_area'),('area','area')]:
                    p=a.get(field) or {}
                    if p.get('id'): locations[(aid,kind)]={'artist_id':aid,'area_id':p['id'],'name':p.get('name',''),'relationship':kind,'type':p.get('type','')}
            coverage.append({'country':country,'sample':len(rows),'with_begin_area':sum(bool(a.get('begin-area')) for a in rows),'with_main_area':sum(bool(a.get('area')) for a in rows),'search_total':data.get('count','')})
            print(country,len(rows),flush=True)
        except Exception as e:
            errors.append(f'{country}: {e}'); print(errors[-1],flush=True)
        save()
    if not artists: raise SystemExit('No artists retrieved; see audit_report.md')
if __name__=='__main__': main()
