#!/usr/bin/env python3
"""Régénère le flux Google Merchant de mesbonbons.net et relève le stock.
Lit products.json (id ERP, adresse, EAN vérifié), relit chaque page produit publique
(prix TTC, disponibilité, stock, image, nom, description), écrit feed.tsv,
ajoute une ligne par produit à stock-history.csv et résume dans status.json.
Lecture seule sur le site ; aucune écriture ailleurs que dans ce dépôt."""
import concurrent.futures as cf, urllib.request, urllib.parse, re, json, time, html, csv, os, sys, datetime, zoneinfo, math
SPLIT=re.compile(r'"\]\)</script><script>self\.__next_f\.push\(\[1,"')
def clean(t): return re.sub(r'\s+',' ',html.unescape(re.sub('<[^>]+>',' ',urllib.parse.unquote(t or '')))).strip()
def get(p):
    u='https://www.mesbonbons.net/fr/shop/'+p['slug']; s=None
    for t in range(3):
        try: s=urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'Mozilla/5.0 (flux Merchant Aives pour Fladis)'}),timeout=30).read().decode('utf-8','replace'); break
        except Exception as e: err=str(e); time.sleep(3)
    if s is None: return dict(p,err=err)
    r=dict(p,link=u)
    m=re.search(r'<script type="application/ld\+json">(.*?)</script>',s,re.S)
    if m:
        try:
            j=json.loads(m.group(1)); o=j.get('offers') or {}
            r.update(price=o.get('price'),availability=o.get('availability'),ld_desc=j.get('description'),ld_name=j.get('name'),
                     brand=(j.get('brand') or {}).get('name') if isinstance(j.get('brand'),dict) else j.get('brand'))
        except Exception: pass
    t=SPLIT.sub('',s).replace('\\"','"'); i=t.find('{"productId":'+str(p['id'])+',"productImages"')
    if i>=0:
        seg=t[i:i+20000]
        g=lambda k:(lambda m: m.group(1) if m else None)(re.search(r'"'+k+r'":"((?:[^"\\]|\\.)*)"',seg))
        n=re.search(r'"numberInStock":(-?[\d.]+)',seg)
        r.update(name=g('name'),cover=g('coverPath'),stock=n.group(1) if n else None,desc=clean(g('description')))
    h=re.search(r'<h1[^>]*>(.*?)</h1>',s,re.S); r['h1']=html.unescape(re.sub('<[^>]+>','',h.group(1))).strip() if h else None
    return r
# Mode « --erp rapport.json » : la quantité vient du rapport ERP de l'entrepôt UDLG ; le prix payé (TVAC, remises comprises) et la
# disponibilité viennent de la liste publique de la boutique (200 fiches par page). Aucune page produit n'est lue. Le prix du rapport
# n'est jamais écrit, le stock du site ne remplace jamais la quantité ERP, et titre, description, image et lien restent ceux du flux
# précédent. Les prix professionnels de candy-stock.com ne sont pas concernés.
ENTREPOT="Stock L'Univers de la Gourmandise"; AGE_RAPPORT_H=2.5; PAGE=200; MAX_PERDUES=30
def nombre(x): return type(x) in (int,float) and math.isfinite(x)  # un booléen ou un texte n'est pas un nombre
def lire_page(n):
    u=f'https://www.mesbonbons.net/fr/shop?PageSize={PAGE}&PageNumber={n}'
    for t in range(3):
        try: return urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'Mozilla/5.0 (flux Merchant Aives pour Fladis)'}),timeout=60).read().decode('utf-8','replace')
        except Exception: time.sleep(3)
    raise SystemExit(f'Liste refusée : page {n} illisible')
def extraire(s):
    """Fiches d'une page de liste, réduites aux seuls champs autorisés (costPrice et le reste ne sont jamais copiés), et metaData."""
    try:
        flux=''.join(json.loads('"'+m+'"') for m in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>',s,re.S))
        P,fin=json.JSONDecoder().raw_decode(flux,flux.index('"products":[')+11)
        if not flux.startswith(',"metaData":',fin): raise ValueError
        meta=json.JSONDecoder().raw_decode(flux,fin+12)[0]
        return [{'id':str(x['productId']),'slug':x['slug'],'prix':x['pricing']['priceWithVat'],'stock':x['numberInStock'],'drapeau':x['allowedToBuyWithoutStock']} for x in P],meta
    except (ValueError,KeyError,TypeError): raise SystemExit('Liste refusée : page de forme inattendue')
def lire_liste(lire):
    """Toute la liste, ou rien : pagination, compteur et ids uniques doivent concorder."""
    fiches={}; n=1; pages=total=None
    while pages is None or n<=pages:
        P,m=extraire(lire(n))
        if pages is None:
            pages,total=m.get('pageCount'),m.get('totalItemCount')
            if type(pages) is not int or type(total) is not int or total<1 or pages!=(total+PAGE-1)//PAGE: raise SystemExit('Liste refusée : compteur incohérent')
        if (m.get('pageNumber'),m.get('pageSize'),m.get('pageCount'),m.get('totalItemCount'))!=(n,PAGE,pages,total): raise SystemExit(f'Liste refusée : pagination changée à la page {n}')
        if len(P)!=(PAGE if n<pages else total-(pages-1)*PAGE): raise SystemExit(f'Liste refusée : page {n} incomplète')
        for x in P:
            if x['id'] in fiches: raise SystemExit('Liste refusée : fiche en double')
            fiches[x['id']]=x
        n+=1
    return fiches
HISTORIQUE_JOURS=7  # le fichier reste borné ; les lignes plus anciennes restent dans les commits Git précédents
def historique_a_garder(releve):
    """Lignes des 7 jours précédant ce relevé, sans celles du même horodatage (remplacées). Refuse de revenir en arrière."""
    if not os.path.exists('stock-history.csv'): return []
    with open('stock-history.csv',newline='',encoding='utf-8') as fi: L=list(csv.reader(fi,delimiter=';'))[1:]
    if any(l[0]>releve for l in L): raise SystemExit(f'Relevé {releve} antérieur au dernier historique : rien écrit')
    debut=(datetime.datetime.strptime(releve,'%Y-%m-%d %H:%M')-datetime.timedelta(days=HISTORIQUE_JOURS)).strftime('%Y-%m-%d %H:%M')
    return [l for l in L if debut<=l[0]<releve]
def depuis_erp(P,rapport,maintenant,lire=lire_page):
    lu=datetime.datetime.fromisoformat(rapport['lu_a'].replace('Z','+00:00'))
    age=(maintenant-lu).total_seconds()/3600
    if not 0<=age<=AGE_RAPPORT_H: raise SystemExit(f'Rapport ERP refusé : âge {age:.1f} h')
    if rapport['entrepot']!=ENTREPOT or rapport['lignes_rapport']<3000: raise SystemExit('Rapport ERP refusé : entrepôt ou taille inattendus')
    E={x['id']:x for x in rapport['produits']}
    if len(E)!=len(rapport['produits']): raise SystemExit('Rapport ERP refusé : fiche en double')
    if any(not nombre(x.get('quantite')) for x in E.values() if x['statut']=='lu'): raise SystemExit('Rapport ERP refusé : quantité illisible')
    if any(p['id'] not in E for p in P): raise SystemExit('Rapport ERP refusé : fiches demandées manquantes')
    with open('feed.tsv',encoding='utf-8') as fi: flux={l['id']:l for l in csv.DictReader(fi,delimiter='\t')}
    L=lire_liste(lire); R=[]; perdues=0
    for p in P:
        e=E[p['id']]; f=flux.get(p['id']); c=L.get(p['id'])
        base=dict(p,stock=None,price=None,availability='',hors=not f)
        if e['statut']=='lu': q=e['quantite']; base['stock']=str(int(q)) if q==int(q) else str(q)  # absent de l'ERP : vide, jamais 0
        if f: base.update(link=f['link'],cover=f['image_link'],h1=f['title'],ld_desc=f['description'],brand=f['brand'])
        if c and c['slug']==p['slug']:
            if not (nombre(c['prix']) and c['prix']>0 and nombre(c['stock']) and type(c['drapeau']) is bool): raise SystemExit(f"Liste refusée : valeur illisible (fiche {p['id']})")
            base.update(price=c['prix'],availability='InStock' if c['stock']>0 or c['drapeau'] else 'OutOfStock')  # règle du site
        else:
            base['exclu']='adresse différente dans la liste' if c else 'absent de la liste'; perdues+=bool(f)
        R.append(base)
    if perdues>MAX_PERDUES: raise SystemExit(f'Liste refusée : {perdues} fiches du flux introuvables')
    return R,lu
def main(argv=()):
    P=json.load(open('products.json')); maintenant=datetime.datetime.now(datetime.timezone.utc); source={}
    heure=lambda d: d.astimezone(zoneinfo.ZoneInfo('Europe/Brussels')).strftime('%Y-%m-%d %H:%M')
    if argv[:1]==['--erp']:
        R,lu=depuis_erp(P,json.load(open(argv[1])),maintenant)
        # Une seule colonne de date dans le CSV : la plus ancienne des deux sources (borne d'âge), jamais rajeunie.
        source={'source':'erp+liste','releve_erp':heure(lu),'releve_liste':heure(maintenant),'date_releve':'la plus ancienne des deux sources',
                'absentes_erp':sum(1 for r in R if r['stock'] is None),'absentes_liste':sum(1 for r in R if r.get('exclu'))}
        maintenant=min(lu,maintenant)
    else:
        with cf.ThreadPoolExecutor(4) as ex: R=list(ex.map(get,P))
    now=heure(maintenant)
    feed=[];excl={};hist=[]
    for r in R:
        try: price=float(r.get('price'))
        except: price=0
        desc=clean(r.get('ld_desc')) or r.get('desc') or ''
        title=r.get('h1') or r.get('ld_name') or r.get('name')
        hist.append([now,r['id'],r['slug'],r.get('stock'),'in_stock' if 'InStock' in str(r.get('availability')) else ('out_of_stock' if r.get('availability') else ''),f'{price:.2f}' if price else '',r.get('err','')])
        why='page illisible' if r.get('err') else r['exclu'] if r.get('exclu') else 'hors flux au dernier relevé du site' if r.get('hors') else 'prix absent' if not price else 'image absente' if not r.get('cover') else 'description vide' if len(desc)<20 else 'titre absent' if not title else None
        if why: excl[why]=excl.get(why,0)+1; continue
        feed.append({'id':r['id'],'title':title[:150],'description':desc[:5000],'link':r['link'],'image_link':r['cover'],
            'availability':'in_stock' if 'InStock' in str(r.get('availability')) else 'out_of_stock','price':f'{price:.2f} EUR',
            'brand':(r.get('brand') or '').strip(),'gtin':r['gtin'],'identifier_exists':'yes','condition':'new'})
    if len(feed)<0.8*len(P): raise SystemExit(f'Flux anormalement court ({len(feed)}/{len(P)}) : feed.tsv non remplacé')
    garde=historique_a_garder(now)  # avant toute écriture
    # L'historique temporaire est complet avant le premier remplacement : une erreur ici laisse les quatre fichiers précédents.
    with open('stock-history.csv.tmp','w',newline='',encoding='utf-8') as f:
        w=csv.writer(f,delimiter=';'); w.writerow(['releve','id','adresse','stock','disponibilite','prix_TTC','erreur']); w.writerows(garde+hist)
    with open('feed.tsv','w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,list(feed[0]),delimiter='\t'); w.writeheader(); w.writerows(feed)
    os.replace('stock-history.csv.tmp','stock-history.csv')
    # État courant borné pour Charlie : le seul relevé qui vient d'être fait, écrit à côté puis renommé (jamais un fichier à moitié écrit).
    with open('stock-courant.csv.tmp','w',newline='',encoding='utf-8') as f:
        w=csv.writer(f,delimiter=';'); w.writerow(['releve','id','adresse','stock','disponibilite','prix_TTC','erreur']); w.writerows(hist)
    os.replace('stock-courant.csv.tmp','stock-courant.csv')
    st={'releve':now,'produits':len(P),'dans_flux':len(feed),'en_stock':sum(1 for x in feed if x['availability']=='in_stock'),'exclus':excl,**source}
    json.dump(st,open('status.json','w'),ensure_ascii=False,indent=1); print(json.dumps(st,ensure_ascii=False))
if __name__=='__main__': main(sys.argv[1:])
