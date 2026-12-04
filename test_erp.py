# python3 -m unittest test_erp  (aucun réseau : fichiers fictifs, pages de liste simulées)
import unittest, os, tempfile, datetime, csv, json
from unittest.mock import patch
import refresh
UTC=datetime.timezone.utc; NOW=datetime.datetime(2026,12,4,12,0,tzinfo=UTC)
def prod(i): return {'id':str(i),'slug':f'p{i}','gtin':'5400000000001'}
def carte(i,**k):
    return {'productId':i,'slug':f'p{i}','numberInStock':5,'allowedToBuyWithoutStock':False,'costPrice':'SECRET','pricing':{'priceWithVat':6.99},**k}
def html(cartes,**meta):
    flux='x:{"products":'+json.dumps(cartes)+',"metaData":'+json.dumps(meta)+'}'
    return '<script>self.__next_f.push([1,'+json.dumps(flux)+'])</script>'
class Erp(unittest.TestCase):
    def setUp(self):
        self.old=os.getcwd(); self.d=tempfile.TemporaryDirectory(); os.chdir(self.d.name)
        self.P=[prod(i) for i in range(1,8)]
        json.dump(self.P,open('products.json','w'))
        with open('feed.tsv','w') as f:  # la fiche 7 n'est pas dans le flux précédent
            f.write('id\ttitle\tdescription\tlink\timage_link\tavailability\tprice\tbrand\tgtin\tidentifier_exists\tcondition\n')
            for i in range(1,7): f.write(f'{i}\tT{i}\tdescription assez longue pour passer\tl\timg\tin_stock\t6.99 EUR\tB\t5\tyes\tnew\n')
        # 8 fiches sur la boutique, 4 par page ; 2 : stock négatif acheté sans stock ; 3 : épuisée ; 4 : remise.
        self.cartes=[carte(1),carte(2,numberInStock=-3,allowedToBuyWithoutStock=True),carte(3,numberInStock=0),carte(4,pricing={'priceWithVat':4.99}),
                     carte(5),carte(6),carte(7),carte(99)]
        self.p=patch.object(refresh,'PAGE',4); self.p.start(); self.net=patch('urllib.request.urlopen',side_effect=AssertionError('réseau')); self.net.start()
        self.demandes=[]; self.meta={}
    def tearDown(self): self.net.stop(); self.p.stop(); os.chdir(self.old); self.d.cleanup()
    def lire(self,n):
        self.demandes.append(n); c=self.cartes[(n-1)*4:n*4]
        return html(c,**{'pageNumber':n,'pageSize':4,'pageCount':2,'totalItemCount':8,**self.meta.get(n,{})})
    def rapport(self,**k):
        pr=[{'id':str(i),'statut':'lu','quantite':float(q),'prix_tvac':8.0} for i,q in {1:12,2:-8,3:2,4:20,5:0,6:3,7:9}.items()]
        pr[5]={'id':'6','statut':'absent_du_rapport'}
        return {'lu_a':'2026-12-04T11:00:00Z','entrepot':refresh.ENTREPOT,'lignes_rapport':7000,'produits':pr,**k}
    def lancer(self,**k):
        json.dump(self.rapport(lu_a=(datetime.datetime.now(UTC)-datetime.timedelta(minutes=40)).isoformat(),**k),open('rapport.json','w'))
        with patch.object(refresh.depuis_erp,'__defaults__',(self.lire,)): refresh.main(['--erp','rapport.json'])
        lit=lambda f,d: {x['id']:x for x in csv.DictReader(open(f),delimiter=d)}
        return lit('stock-courant.csv',';'),lit('feed.tsv','\t'),json.load(open('status.json'))
    def test_sources_et_dates(self):
        c,f,s=self.lancer(); v=lambda i:(c[i]['stock'],c[i]['disponibilite'],c[i]['prix_TTC'])
        self.assertEqual(self.demandes,[1,2])                     # la liste seulement, aucune page produit
        self.assertEqual(v('1'),('12','in_stock','6.99'))         # quantité ERP, prix du site (jamais le 8,00 de l'ERP), pas le stock 5 du site
        self.assertEqual(v('2'),('-8','in_stock','6.99'))
        self.assertEqual(v('3'),('2','out_of_stock','6.99'))
        self.assertEqual(v('4'),('20','in_stock','4.99'))         # remise
        self.assertEqual(v('6'),('','in_stock','6.99'))           # absente de l'ERP : vide, jamais 0 ni le stock du site
        self.assertEqual(v('7'),('9','in_stock','6.99'))          # hors flux : observée dans le CSV, pas ajoutée au flux
        self.assertNotIn('7',f); self.assertEqual((f['4']['price'],f['3']['availability'],f['1']['title']),('4.99 EUR','out_of_stock','T1'))
        self.assertEqual({x['releve'] for x in c.values()},{s['releve_erp']}); self.assertEqual(s['releve'],s['releve_erp']); self.assertLess(s['releve'],s['releve_liste'])
        self.assertEqual((s['source'],s['absentes_erp'],s['absentes_liste']),('erp+liste',1,0))
        for n in ('stock-courant.csv','feed.tsv','stock-history.csv','status.json'): self.assertNotIn('SECRET',open(n).read())
    def test_fiche_perdue_ou_autre_adresse(self):
        self.cartes[0]=carte(98); self.cartes[3]=carte(4,slug='autre')
        R,_=refresh.depuis_erp(self.P,self.rapport(),NOW,self.lire); r={x['id']:x for x in R}
        self.assertEqual((r['1']['stock'],r['1']['availability'],r['1']['price'],r['1']['exclu']),('12','',None,'absent de la liste'))
        self.assertEqual((r['4']['availability'],r['4']['price'],r['4']['exclu']),('',None,'adresse différente dans la liste'))
        with patch.object(refresh,'MAX_PERDUES',1), self.assertRaises(SystemExit): refresh.depuis_erp(self.P,self.rapport(),NOW,self.lire)
    def refuse(self):
        avant=open('feed.tsv').read()
        with self.assertRaises(SystemExit): self.lancer()
        self.assertEqual(open('feed.tsv').read(),avant); self.assertFalse(os.path.exists('stock-courant.csv'))
    def test_liste_incoherente_refusee(self):
        base=list(self.cartes)
        for meta in ({1:{'totalItemCount':9}},{1:{'pageCount':3}},{2:{'totalItemCount':7}},{2:{'pageNumber':1}},{2:{'pageSize':30}},{1:{'totalItemCount':None}}):
            self.meta=meta; self.refuse()
        self.meta={}
        for cartes in (base[:7],base[:7]+[base[0]],base[:3]):
            self.cartes=cartes; self.refuse()
        self.lire=lambda n:'<html>panne</html>'; self.refuse()
    def test_valeur_illisible_refusee(self):
        base=list(self.cartes)
        for k in ({'pricing':{'priceWithVat':0}},{'pricing':{'priceWithVat':'6.99'}},{'pricing':{'priceWithVat':True}},{'pricing':{'priceWithVat':float('nan')}},
                  {'pricing':{}},{'numberInStock':False},{'numberInStock':None},{'allowedToBuyWithoutStock':None}):
            self.cartes=[carte(1,**k)]+base[1:]; self.refuse()
    def test_marge_de_2h30(self):
        refresh.depuis_erp(self.P,self.rapport(lu_a='2026-12-04T09:31:00Z'),NOW,self.lire)
    def test_historique_borne_a_7_jours(self):
        tete='releve;id;adresse;stock;disponibilite;prix_TTC;erreur\n'
        def ligne(d): return f'{d};1;p1;1;in_stock;6.99;\n'
        open('stock-history.csv','w').write(tete+''.join(ligne(d) for d in ('2026-11-27 11:59','2026-11-27 12:00','2026-12-02 11:53','2026-12-04 12:00')))
        self.assertEqual([l[0] for l in refresh.historique_a_garder('2026-12-04 12:00')],['2026-11-27 12:00','2026-12-02 11:53'])
        c,f,s=self.lancer()  # relevé d'aujourd'hui : l'historique plus ancien que 7 jours sort, le nouveau bloc est ajouté
        h=list(csv.DictReader(open('stock-history.csv'),delimiter=';'))
        self.assertEqual([x for x in h if x['releve']==s['releve']],list(c.values()))
        avant=open('feed.tsv').read()
        open('stock-history.csv','w').write(tete+ligne('2099-01-01 00:00'))
        with self.assertRaises(SystemExit): self.lancer()
        self.assertEqual(open('feed.tsv').read(),avant)
    def test_erreur_historique_ne_remplace_rien(self):
        avant=open('feed.tsv').read(); vrai=open
        def ouvrir(nom,*a,**k):
            if nom=='stock-history.csv.tmp' and moment=='ouverture': raise OSError('simulée')
            f=vrai(nom,*a,**k)
            if nom=='stock-history.csv.tmp':
                def ecrire(*_): raise OSError('simulée')
                f.write=ecrire
            return f
        for moment in ('ouverture','écriture'):
            with patch('builtins.open',ouvrir), self.assertRaises(OSError): self.lancer()
            self.assertEqual(vrai('feed.tsv').read(),avant)
            for n in ('stock-courant.csv','stock-history.csv','status.json'): self.assertFalse(os.path.exists(n),n)
    def test_rapport_refuse_sans_lire_la_liste(self):
        double=self.rapport()['produits']; double.append(dict(double[0],quantite=9.0))
        faux=self.rapport()['produits']; faux[0]['quantite']=False
        nan=self.rapport()['produits']; nan[0]['quantite']=float('nan')
        for k in [{'lu_a':'2026-12-04T09:29:00Z'},{'lu_a':'2026-12-04T13:00:00Z'},{'entrepot':'Stock Candy-Stock'},{'lignes_rapport':10},{'produits':[]},{'produits':double},{'produits':faux},{'produits':nan}]:
            with self.assertRaises(SystemExit): refresh.depuis_erp(self.P,self.rapport(**k),NOW,self.lire)
        self.assertEqual(self.demandes,[])
if __name__=='__main__': unittest.main()
