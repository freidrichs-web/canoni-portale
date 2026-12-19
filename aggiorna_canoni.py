"""Accordi territoriali per i contratti d'affitto a canone concordato (legge 431/1998, D.M. 16/01/2017).

Per ogni comune di fonti.json cerca sulle pagine ufficiali i PDF dell'accordo e dei suoi allegati,
scarica solo quelli nuovi o cambiati, ne salva il testo (con OCR se il PDF è una scansione) e prova a
leggere le fasce di oscillazione (valori minimi e massimi per zona). Le fasce lette in automatico vanno
controllate: quelle verificate a mano si scrivono in dati/fasce_verificate.csv, che lo script non tocca.

Uso: python aggiorna_canoni.py [codice_istat ...]   (vuoto = tutti)"""

from __future__ import annotations

import csv
import unicodedata
import gzip
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

BASE = Path(__file__).resolve().parent
DATI = BASE / "dati"
STATO = DATI / "stato.json"
OGGI = date.today()
PAROLE_LINK = ("accordo", "canone concordato", "canone-concordato", "concordat", "allegat", "fasce", "zone",
               "zonizz", "tabell")
# User-Agent breve: alcuni siti (per esempio la Regione Marche) servono una pagina diversa a quello completo di Chrome
HEADERS = {"User-Agent": "Mozilla/5.0"}
S = requests.Session()
S.headers.update(HEADERS)
PROXY_ELENCHI = (
    "https://cdn.jsdelivr.net/gh/proxifly/free-proxy-list@main/proxies/countries/IT/data.txt",
    "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&proxy_format=protocolipport"
    "&format=text&country=it&timeout=10000",
)
_proxy_host: dict[str, dict] = {}
_proxy_elenco: list[str] = []


def carica_proxy() -> None:
    if _proxy_elenco:
        return
    for u in PROXY_ELENCHI:
        try:
            _proxy_elenco.extend(x.strip().replace("socks5://", "socks5h://")
                                 for x in requests.get(u, timeout=60).text.split() if "://" in x)
        except requests.RequestException:
            pass


def get(url: str, timeout: int = 120) -> requests.Response | None:
    """GET diretto; se il sito rifiuta i server di GitHub prova i proxy pubblici italiani (traffico HTTPS
    con verifica del certificato: il proxy fa solo da tunnel)."""
    host = urlparse(url).netloc
    for _ in range(2):
        try:
            r = S.get(url, timeout=timeout, proxies=_proxy_host.get(host, {}))
            if r.status_code == 200:
                return r
            if r.status_code in (404, 410):
                print(f"  non trovato ({r.status_code}): {url}")
                return None
        except requests.RequestException:
            pass
        time.sleep(3)
    carica_proxy()
    for p in _proxy_elenco[:60]:
        prox = {"http": p, "https": p}
        try:
            r = S.get(url, timeout=(8, 60), proxies=prox)
            if r.status_code == 200:
                _proxy_host[host] = prox
                return r
        except requests.RequestException:
            continue
    print(f"  non raggiungibile: {url}")
    return None


def trova_pdf(cfg: dict) -> list[dict]:
    trovati = {u: {"url": u, "testo": unquote(Path(urlparse(u).path).name)} for u in cfg.get("file", [])}
    for pagina in cfg.get("pagine", []):
        r = get(pagina)
        if r is None or "html" not in r.headers.get("Content-Type", "html"):
            continue
        for a in BeautifulSoup(r.text, "html.parser").find_all("a", href=True):
            href = urljoin(r.url, a["href"].strip())
            testo = " ".join(a.get_text(" ").split())
            tl = (testo + " " + unquote(href)).lower()
            pdf = href.lower().split("?")[0].endswith(".pdf") or "download" in href.lower() \
                or "/documents/" in href.lower() or "ocmultibinary" in href.lower() or "/protected/" in href.lower()
            if pdf and any(k in tl for k in PAROLE_LINK):
                trovati.setdefault(href, {"url": href, "testo": testo or unquote(Path(urlparse(href).path).name)})
    return list(trovati.values())


def testo_pdf(b: bytes) -> tuple[str, str]:
    """Testo del PDF; se non ha testo (scansione) OCR in italiano sulle prime 40 pagine."""
    with tempfile.TemporaryDirectory() as d:
        pdf = Path(d) / "f.pdf"
        pdf.write_bytes(b)
        t = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, timeout=600).stdout \
            .decode("utf-8", "replace")
        pagine = re.search(r"Pages:\s+(\d+)", subprocess.run(["pdfinfo", str(pdf)], capture_output=True,
                                                             timeout=60).stdout.decode("utf-8", "replace"))
        n_pag = int(pagine.group(1)) if pagine else 1
        if len(re.sub(r"\s", "", t)) > 100 * n_pag:  # almeno 100 caratteri per pagina: PDF con testo vero
            return t, "testo"
        subprocess.run(["pdftoppm", "-r", "200", "-l", "40", "-png", str(pdf), str(Path(d) / "p")],
                       capture_output=True, timeout=1200)
        pezzi = []
        for img in sorted(Path(d).glob("p*.png")):
            pezzi.append(subprocess.run(["tesseract", str(img), "-", "-l", "ita"], capture_output=True,
                                        timeout=300).stdout.decode("utf-8", "replace"))
        return "\n\f".join(pezzi), "ocr"


RE_NUM = re.compile(r"(?<![\d.,])(\d{1,3},\d{1,2}|\d{1,3}(?=\s*€))(?![\d.,])")  # 8,50 oppure 97 €
RE_ZONA = re.compile(r"\b(zona|microzona|area|fascia|sub-?fascia|quartiere)\b", re.I)


def fasce_lette(testo: str) -> list[dict]:
    """Righe che sembrano una fascia di oscillazione: un'etichetta di zona e almeno due importi
    (€/m² al mese tra 1 e 40, o all'anno tra 12 e 480). Da verificare sempre."""
    righe, zona = [], ""
    for riga in testo.splitlines():
        r = " ".join(riga.split())
        if not r:
            continue
        if (RE_ZONA.search(r) or re.match(r"(?i)^contratti\b", r)) and len(r) < 120 and not RE_NUM.search(r):
            zona = r
        nums = [float(n.replace(",", ".")) for n in RE_NUM.findall(r)]
        mese = [n for n in nums if 1 <= n <= 40]
        anno = [n for n in nums if 12 <= n <= 480]
        if len(nums) >= 2 and (len(mese) >= 2 or len(anno) >= 2):
            etichetta = RE_NUM.sub(" ", r).replace("€", " ")
            etichetta = " ".join(etichetta.split())[:120]
            righe.append({"zona": zona, "riga": etichetta, "valori": " ".join(f"{n:g}" for n in nums[:8]),
                          "minimo": min(nums), "massimo": max(nums)})
    return righe


def nome_file(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", unquote(s)).strip("_").lower()
    return (s[:80] or "documento")


def registra(stato: dict, cod: str, cfg: dict, url: str, titolo: str, b: bytes) -> None:
    """Salva testo e fasce lette di un PDF e lo annota in stato.json."""
    impronta = hashlib.sha256(b).hexdigest()
    prec = stato["file"].get(url, {})
    if prec.get("sha256") == impronta:
        return
    testo, metodo = testo_pdf(b)
    base = nome_file(Path(urlparse(url.split("#")[-1] if "#" in url else url).path).stem)
    if "/protected/" in url or len(base) < 6 or base.startswith("doc"):
        # indirizzi senza nome del file (per esempio /portale/protected/259287/...): nome dal testo del link
        base = nome_file(titolo)[:60] + "_" + hashlib.sha256(url.encode()).hexdigest()[:6]
    cartella = DATI / "comuni" / cod
    cartella.mkdir(parents=True, exist_ok=True)
    (cartella / f"{base}.txt").write_text(testo, encoding="utf-8")
    fasce = fasce_lette(testo)
    with (cartella / f"{base}_fasce_lette.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["zona", "riga", "valori", "minimo", "massimo"], delimiter=";")
        w.writeheader()
        w.writerows(fasce)
    stato["file"][url] = {"codice_istat": cod, "comune": cfg["comune"], "titolo": titolo[:200],
                          "file_testo": f"comuni/{cod}/{base}.txt", "metodo": metodo, "caratteri": len(testo),
                          "righe_fasce": len(fasce), "sha256": impronta, "scaricato": str(OGGI),
                          "nuovo_dal": prec.get("nuovo_dal") or str(OGGI)}
    print(f"  {titolo[:70]}: {len(testo)} caratteri ({metodo}), {len(fasce)} righe di fasce")


# ------------------------------------------------------------------ a quale comune appartiene un documento
_COMUNI: list[dict] = []


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", t).split()) + " "


def comuni() -> list[dict]:
    if not _COMUNI:
        with (BASE / "comuni_istat.csv").open(encoding="utf-8") as f:
            _COMUNI.extend(csv.DictReader(f, delimiter=";"))
    return _COMUNI


def comune_del_documento(cod: str, cfg: dict, titolo: str, url: str) -> tuple[str, dict]:
    """Le pagine delle associazioni elencano spesso gli accordi di tutti i comuni della provincia (es. «– Pozzuoli»).
    Se il titolo del link (o, in mancanza, il nome del file) nomina un altro comune della stessa provincia, il
    documento va sotto quel comune. Vince il nome che compare per primo nel titolo («Meta di Sorrento» è Meta)."""
    mio = next((c for c in comuni() if c["codice_istat"] == cod), None)
    if mio is None:
        return cod, cfg
    t_titolo = norm(titolo)
    t_file = norm(Path(urlparse(url.split("#")[0]).path).stem.replace("_", " ").replace("-", " "))
    t_file_unito = t_file.replace(" ", "")
    stessi = [c for c in comuni() if c["sigla_provincia"] == mio["sigla_provincia"]]
    primi = {}
    for c in stessi:
        w = norm(c["comune"]).split()
        primi[w[0]] = primi.get(w[0], 0) + 1

    def forme(c):
        nome = norm(c["comune"])
        out = [nome]
        corto = re.split(r" (?:di|del|della|dei|sul|sulla|al|allo|a|in|d) ", nome.strip())[0]
        if len(corto) >= 5:
            out.append(norm(corto))
        parole = nome.split()
        if len(parole) > 1 and len(parole[0]) >= 7 and primi[parole[0]] == 1:
            out.append(norm(parole[0]))  # «Casamicciola» per «Casamicciola Terme»
        if len(parole) > 2 and parole[0] == "san":
            out.append(norm(" ".join(parole[:2])))  # «San Sebastiano sul Vesuvio» = San Sebastiano al Vesuvio
        return out

    trovati = []
    for c in stessi:
        for f in forme(c):
            if f in t_titolo:
                trovati.append((t_titolo.index(f), -len(f), c))
            elif f in t_file or f.replace(" ", "") in t_file_unito:
                trovati.append((1000 + (t_file.find(f) if f in t_file else 0), -len(f), c))
    if not trovati:
        return cod, cfg
    trovati.sort(key=lambda x: (x[0], x[1]))
    c = trovati[0][2]
    if c["codice_istat"] == cod:
        return cod, cfg
    return c["codice_istat"], {"comune": c["comune"]}

# ------------------------------------------------------------------ ricerca di accordi nuovi (una volta al mese)
PAROLE_URL = ("canone-concordato", "canoni-concordati", "canone_concordato", "accordo-territoriale",
              "accordi-territoriali", "accordo_territoriale", "accordo-locale", "locazioni-abitative",
              "locazioni-agevolate", "contratti-agevolati", "affitto-concordato")


def slug(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", t.lower().replace("'", "")).strip("-")


def get_leggero(url: str) -> requests.Response | None:
    """Per le sitemap: un tentativo diretto e, se il sito rifiuta GitHub, al massimo 10 proxy, una volta sola
    per sito (poi si usa quello che ha funzionato). Così un sito lento o chiuso non blocca il giro."""
    host = urlparse(url).netloc
    try:
        r = S.get(url, timeout=(10, 60), proxies=_proxy_host.get(host, {}))
        if r.status_code == 200:
            return r
        if r.status_code in (404, 410) or host in _proxy_host or host in _proxy_provati:
            return None
    except requests.RequestException:
        if host in _proxy_host or host in _proxy_provati:
            return None
    _proxy_provati.add(host)
    carica_proxy()
    for p in _proxy_elenco[:10]:
        prox = {"http": p, "https": p}
        try:
            r = S.get(url, timeout=(8, 60), proxies=prox)
            if r.status_code == 200:
                _proxy_host[host] = prox
                return r
        except requests.RequestException:
            continue
    return None


_proxy_provati: set[str] = set()


def indirizzi_sitemap(dominio: str, limite_file: int = 300) -> list[tuple[str, str]]:
    """Tutti gli indirizzi delle sitemap di un sito (robots.txt, sitemap.xml, sitemap_index.xml, wp-sitemap.xml),
    con la data di ultima modifica quando c'è. Le sitemap sono pubbliche e fatte apposta per essere lette."""
    base = f"https://{dominio}"
    da_leggere = []
    r = get_leggero(f"{base}/robots.txt")
    if r is not None:
        da_leggere += re.findall(r"(?im)^\s*sitemap:\s*(\S+)", r.text)
    da_leggere += [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml", f"{base}/wp-sitemap.xml"]
    visti, trovati, falliti = set(), {}, 0
    inizio = time.time()
    while da_leggere and len(visti) < limite_file and time.time() - inizio < 300:
        u = da_leggere.pop(0)
        if u in visti:
            continue
        visti.add(u)
        r = get_leggero(u)
        if r is None:
            falliti += 1
            if falliti >= 5:
                print(f"    {dominio}: troppi errori, sito saltato per questo giro", flush=True)
                break
            continue
        b = r.content
        if b[:2] == b"\x1f\x8b":
            try:
                b = gzip.decompress(b)
            except OSError:
                continue
        t = b.decode("utf-8", "replace")
        if "<urlset" not in t and "<sitemapindex" not in t:
            continue
        for blocco in re.findall(r"<(?:url|sitemap)>(.*?)</(?:url|sitemap)>", t, re.S):
            loc = re.search(r"<loc>\s*(.*?)\s*</loc>", blocco)
            if not loc:
                continue
            indirizzo = re.sub(r"^<!\[CDATA\[|\]\]>$", "", loc.group(1).strip()).replace("&amp;", "&")
            if "<sitemapindex" in t:
                da_leggere.append(indirizzo)
            else:
                lm = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", blocco)
                trovati[indirizzo] = re.sub(r"^<!\[CDATA\[", "", lm.group(1))[:10] if lm else ""
    return list(trovati.items())


_sitemap_lette: dict[str, list[tuple[str, str]]] = {}


def cerca_nuovi(fonti: dict, stato: dict) -> list[dict]:
    """Cerca nelle sitemap dei siti dei comuni e delle associazioni le pagine sul canone concordato non ancora
    viste; ne legge i PDF degli accordi e restituisce l'elenco delle novità da controllare."""
    viste = stato.setdefault("pagine_viste", {})
    novita = []
    generali = fonti.get("_siti_associazioni", [])
    for cod, cfg in fonti.items():
        if cod.startswith("_"):
            continue
        siti = list(cfg.get("siti", []))
        for p in cfg.get("pagine", []):
            siti.append(urlparse(p).netloc)
        for dominio in dict.fromkeys(siti + generali):
            if dominio not in _sitemap_lette:  # ogni sito si legge una volta sola per giro
                print(f"  sitemap di {dominio}", flush=True)
                try:
                    _sitemap_lette[dominio] = indirizzi_sitemap(dominio)
                except Exception as e:
                    print(f"    errore: {e}")
                    _sitemap_lette[dominio] = []
                print(f"    {len(_sitemap_lette[dominio])} indirizzi", flush=True)
            indirizzi = _sitemap_lette[dominio]
            nome = slug(cfg["comune"].split(" (")[0])
            for u, lastmod in indirizzi:
                ul = unquote(u).lower()
                if not any(k in ul for k in PAROLE_URL):
                    continue
                if dominio in generali and nome not in slug(ul):
                    continue  # nei siti nazionali delle associazioni solo le pagine che nominano il comune
                chiave = f"{cod}|{u}"
                if viste.get(chiave) == (lastmod or "visto"):
                    continue
                viste[chiave] = lastmod or "visto"
                novita.append({"codice_istat": cod, "comune": cfg["comune"], "pagina": u, "modificata": lastmod})
    return novita


def main() -> int:
    fonti = {k: v for k, v in json.loads((BASE / "fonti.json").read_text(encoding="utf-8")).items()
             if not k.startswith("_")}
    cerca = "--cerca" in sys.argv
    scelti = [a for a in sys.argv[1:] if not a.startswith("--")] or list(fonti)
    stato = json.loads(STATO.read_text(encoding="utf-8")) if STATO.exists() else {}
    stato.setdefault("file", {})
    novita = []
    if cerca:
        print("== Ricerca di accordi nuovi nelle sitemap", flush=True)
        tutte = json.loads((BASE / "fonti.json").read_text(encoding="utf-8"))
        novita = cerca_nuovi({k: v for k, v in tutte.items() if k in scelti or k.startswith("_")}, stato)
        print(f"  {len(novita)} pagine nuove o cambiate")
        for n in novita:  # le pagine trovate si leggono come le altre, solo per questo giro
            fonti[n["codice_istat"]] = {**fonti[n["codice_istat"]],
                                        "pagine": fonti[n["codice_istat"]].get("pagine", []) + [n["pagina"]]}
    for cod in scelti:
        cfg = fonti[cod]
        print(f"== {cfg['comune']}", flush=True)
        try:
            candidati = trova_pdf(cfg)
        except Exception as e:
            print(f"  errore nella ricerca: {e}")
            continue
        print(f"  {len(candidati)} documenti trovati")
        for c in candidati:
            r = get(c["url"], timeout=300)
            if r is None:
                continue
            b = r.content
            impronta = hashlib.sha256(b).hexdigest()
            if stato["file"].get(c["url"], {}).get("sha256") == impronta:
                continue
            documenti = []  # (indirizzo, titolo, pdf)
            if b[:4] == b"%PDF":
                documenti.append((c["url"], c["testo"], b))
            elif b[:2] == b"PK":  # archivio ZIP di allegati (per esempio Cagliari): si leggono i PDF dentro
                try:
                    with zipfile.ZipFile(io.BytesIO(b)) as z:
                        for info in z.infolist():
                            if info.filename.lower().endswith(".pdf") and info.file_size < 100 * 1024 * 1024:
                                documenti.append((f"{c['url']}#{info.filename}",
                                                  f"{c['testo'][:80]} - {Path(info.filename).stem}", z.read(info)))
                except zipfile.BadZipFile:
                    pass
            if not documenti:
                continue
            if b[:2] == b"PK":  # l'archivio si annota a parte, così al prossimo giro si salta se è uguale
                stato["file"][c["url"]] = {"codice_istat": cod, "comune": cfg["comune"], "titolo": c["testo"][:200],
                                           "file_testo": "", "metodo": "zip", "caratteri": 0, "righe_fasce": 0,
                                           "sha256": impronta, "scaricato": str(OGGI), "nuovo_dal": str(OGGI)}
            for url_doc, titolo, pdf in documenti:
                cod_doc, cfg_doc = comune_del_documento(cod, cfg, titolo, url_doc)
                if cod_doc != cod:
                    print(f"  -> documento di {cfg_doc['comune']} ({cod_doc}), non di {cfg['comune']}")
                registra(stato, cod_doc, cfg_doc, url_doc, titolo, pdf)
        stato["ultimo_controllo"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        STATO.parent.mkdir(parents=True, exist_ok=True)
        STATO.write_text(json.dumps(stato, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    # elenco leggibile dei documenti per comune
    with (DATI / "documenti.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["codice_istat", "comune", "titolo", "url", "file_testo", "metodo", "righe_fasce", "scaricato"])
        for url, i in sorted(stato["file"].items(), key=lambda x: (x[1]["comune"], x[0])):
            w.writerow([i["codice_istat"], i["comune"], i["titolo"], url, i["file_testo"], i["metodo"],
                        i["righe_fasce"], i["scaricato"]])
    if novita:
        nuovo = not (DATI / "scoperte.csv").exists()
        with (DATI / "scoperte.csv").open("a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";")
            if nuovo:
                w.writerow(["trovata_il", "codice_istat", "comune", "pagina", "modificata"])
            for n in novita:
                w.writerow([str(OGGI), n["codice_istat"], n["comune"], n["pagina"], n["modificata"]])
        (DATI / "novita_del_giro.md").write_text(
            "Pagine nuove o cambiate sul canone concordato da controllare:\n\n" +
            "\n".join(f"- {n['comune']}: {n['pagina']}" + (f" (modificata il {n['modificata']})" if n["modificata"] else "")
                      for n in novita) + "\n", encoding="utf-8")
        STATO.write_text(json.dumps(stato, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    verificate = DATI / "fasce_verificate.csv"
    if not verificate.exists():
        verificate.write_text("codice_istat;comune;accordo_del;tipo_contratto;zona;subfascia;minimo;massimo;unita;"
                              "fonte_url;verificato_il\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
