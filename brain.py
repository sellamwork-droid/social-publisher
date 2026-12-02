"""Centro di controllo e collegamento con i cervelli di AXUX e VOLWICK.

A ogni corsa:
- Calendario : prossimi 7 giorni, per brand e per EN/IT reel/carosello: cosa manca, cosa aspetta il
               "confermato" di Power, cosa è programmato, pubblicato o in errore.
- Numeri     : risultati di ogni post (GET /v2/analytics di Blotato) legati all'ID del contenuto (ID.txt);
               scritti nel cruscotto e, con il secret BRAIN_TOKEN, in MEMORIA/numeri.json di ogni brand,
               così le chat sanno cosa funziona.
- Chi lavora : le chat attive di AXUX e VOLWICK (MEMORIA/sessioni dei due repository, serve BRAIN_TOKEN).
Niente qui può bloccare la pubblicazione: ogni errore va solo nel log.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ROME = ZoneInfo("Europe/Rome")
REPOS = {"AXUX": "sellamwork-droid/Axux", "VOLWICK": "sellamwork-droid/volwick-reel-studio"}
GIORNI = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
# caratteristiche creative salvate nella memoria di ogni reel (campo -> nome leggibile), Power 2/12 01:30
CARATTERISTICHE = {"hook_tipo": "tipo di hook", "argomento": "argomento", "voce": "voce", "stile_visivo": "stile visivo",
                   "struttura": "struttura narrativa", "payoff": "payoff", "cta": "CTA", "categoria": "categoria 80/20"}


def _fascia(d) -> str:
    try:
        d = float(d)
    except (TypeError, ValueError):
        return ""
    return "sotto 20 s" if d < 20 else "20–25 s" if d < 25 else "25–35 s" if d <= 35 else "35–45 s" if d <= 45 else "oltre 45 s"


METRICHE = {  # nome nel cruscotto -> possibili nomi nella risposta di Blotato
    # Blotato v2: latestMetrics.metrics con chiavi camelCase e valori stringa ("viewsCount": "1240"); fino al 30/11 si cercavano
    # solo views_count/likes: i post erano trovati ma i numeri restavano vuoti
    "views": ("viewsCount", "playsCount", "videoViewsCount", "views_count", "views", "viewCount", "video_views", "plays"),
    "likes": ("likesCount", "likes_count", "likes", "likeCount"),
    "comments": ("commentsCount", "comments_count", "comments", "commentCount"),
    "reach": ("reachCount", "reach_count", "reach"),
    "shares": ("sharesCount", "shares_count", "shares", "shareCount"),
    "saves": ("savesCount", "savedCount", "saves_count", "saves", "saved", "bookmarks"),
}


def _it(dt: datetime) -> str:
    return dt.astimezone(ROME).strftime("%Y-%m-%d %H:%M")


def _num(item: dict, names) -> float | None:
    stack = [item]
    while stack:
        d = stack.pop()
        for n in names:
            v = d.get(n)
            if isinstance(v, (int, float)):
                return v
            if isinstance(v, str) and v.replace(".", "", 1).isdigit():
                return float(v)
        stack += [v for v in d.values() if isinstance(v, dict)]
    return None


def _strings(item) -> set[str]:
    out, stack = set(), [item]
    while stack:
        d = stack.pop()
        if isinstance(d, dict):
            stack += list(d.values())
        elif isinstance(d, list):
            stack += d
        elif isinstance(d, (str, int)):
            out.add(str(d).rstrip("/"))
    return out


class GitHub:
    def __init__(self, token: str):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})

    def get(self, repo: str, path: str):
        r = self.s.get(f"https://api.github.com/repos/{repo}/contents/{path}", timeout=60)
        return r.json() if r.status_code == 200 else None

    def read(self, repo: str, path: str) -> tuple[str | None, str | None]:
        j = self.get(repo, path)
        if not j or "content" not in j:
            return None, None
        return base64.b64decode(j["content"]).decode("utf-8", "replace"), j["sha"]

    def write(self, repo: str, path: str, text: str, msg: str) -> bool:
        old, sha = self.read(repo, path)
        if old == text:
            return True
        body = {"message": msg, "content": base64.b64encode(text.encode()).decode(),
                "committer": {"name": "Social Publisher", "email": "noreply@anthropic.com"}}
        if sha:
            body["sha"] = sha
        r = self.s.put(f"https://api.github.com/repos/{repo}/contents/{path}", json=body, timeout=60)
        return r.status_code in (200, 201)


class Brain:
    def __init__(self, pub, log):
        self.pub, self.log = pub, log
        tok = os.environ.get("BRAIN_TOKEN", "")
        self.gh = GitHub(tok) if tok else None
        self.tz = ZoneInfo(pub.cfg.get("package_timezone", "Europe/Rome"))

    # ------------------------------------------------------------ pacchetti
    def _packages(self, brand: str) -> dict[str, tuple[str, bool]]:
        st = self.pub.storage
        out = {n: (r, True) for n, r in st.published_packages(brand).items()}
        out.update({n: (r, False) for n, r in st.packages(brand).items()})
        return out

    def calendario(self) -> None:
        today = self.pub.now.astimezone(self.tz).date()
        rows = []
        for brand in self.pub.cfg["brands"]:
            pk = self._packages(brand)
            for i in range(7):
                d = today + timedelta(days=i)
                label = ("OGGI " if i == 0 else "domani " if i == 1 else "") + f"{GIORNI[d.weekday()]} {d:%d/%m}"
                row = ["'" + label, brand]  # apostrofo: Sheets non lo trasforma in data
                for lang, tipo in (("EN", "REEL"), ("EN", "CAROSELLI"), ("IT", "REEL"), ("IT", "CAROSELLI")):
                    row.append(self._cella(pk.get(f"{lang}/{tipo}/{d.isoformat()}")))
                rows.append(row)
        rows.sort(key=lambda r: (r[0].split()[-1][3:] + r[0].split()[-1][:2], r[1]))
        self.pub.sheet.replace("Calendario", rows)

    def _cella(self, found) -> str:
        if not found:
            return "— manca"
        ref, pubblicato = found
        st = self.pub.storage
        try:
            files = st.list_files(ref)
            if not any(f.lower().startswith("confermato") for f in files):
                return "⏳ aspetta il tuo confermato"
            state = {k: v for k, v in st.read_state(ref).items() if v.get("stato") != "saltato"}
        except Exception as e:
            return f"? {str(e)[:60]}"
        if not state:
            return "✓ confermato, in coda"
        c = {}
        for v in state.values():
            c[v.get("stato", "")] = c.get(v.get("stato", ""), 0) + 1
        n = len(state)
        if c.get("errore") or c.get("fallito"):
            return f"✖ ERRORE {c.get('errore', 0) + c.get('fallito', 0)}/{n} (vedi Stato)"
        if c.get("pubblicato") == n:
            return f"● pubblicato {n}/{n}"
        parts = []
        if c.get("pubblicato"):
            parts.append(f"pubblicato {c['pubblicato']}")
        if c.get("programmato"):
            parts.append(f"programmato {c['programmato']}")
        return "◐ " + " · ".join(parts) + f" (su {n})"

    # ------------------------------------------------------------ numeri
    def numeri(self) -> None:
        api = self.pub.api
        if api.dry_run:
            return
        # indice dei post del sistema (ultimi 45 giorni): postSubmissionId -> dati
        today = self.pub.now.astimezone(self.tz).date()
        index = {}
        senza_cid: dict[str, list[str]] = {}   # consegna del portale -> post senza l'ID del contenuto
        for brand, bcfg in self.pub.cfg["brands"].items():
            for name, (ref, _) in self._packages(brand).items():
                try:
                    # i pacchetti del portale si chiamano EN/REEL/2026-11-23~ab12cd34: prima del 30/11 la data non si leggeva
                    # e tutti i post del portale restavano fuori dai numeri («59 post letti da Blotato, 0 del sistema»)
                    d = date.fromisoformat(name.rsplit("/", 1)[-1].split("~", 1)[0])
                except ValueError:
                    continue
                if not (today - timedelta(days=45) <= d <= today):
                    continue
                for key, rec in self.pub.storage.read_state(ref).items():
                    if rec.get("postSubmissionId") and rec.get("stato") in ("programmato", "pubblicato"):
                        if not rec.get("cid") and str(ref).startswith("portale::"):
                            senza_cid.setdefault(str(ref).split("::", 1)[1], []).append(rec["postSubmissionId"])
                        acc = bcfg["accounts"].get(key.split(":")[0], {})
                        index[rec["postSubmissionId"]] = {
                            "brand": brand, "giorno": d.isoformat(), "pkg": name, "key": key,
                            "cid": rec.get("cid", ""), "account": acc.get("nome", key.split(":")[0]),
                            "platform": acc.get("platform", ""), "tipo": name.split("/")[1]}
        # l'ID del contenuto (A0012, V0404) dei post del portale: dalla consegna
        db = getattr(self.pub.portale, "db", None)
        if senza_cid and db:
            ids = list(senza_cid)
            for i in range(0, len(ids), 50):
                for r in db.get("pub_consegne", select="id,contenuto_id", id=f"in.({','.join(ids[i:i + 50])})") or []:
                    for sid in senza_cid.get(r["id"], []):
                        if sid in index:
                            index[sid]["cid"] = r.get("contenuto_id") or ""
        links = self.pub.sheet.links()  # url pubblico -> chiave Stato (dalle verifiche)
        by_key = {f"{v['brand']}|{v['pkg']}|{v['key']}": v for v in index.values()}
        items = []
        for platform in ("instagram", "youtube", "tiktok"):
            try:
                got = api.analytics(platform, 100)
                if got and not getattr(self, "_logged", False):
                    self.log(f"   (analytics: esempio di campi {sorted(got[0].keys())[:25]})")
                    self._logged = True
                items += got
            except Exception as e:
                self.log(f"(numeri {platform} non letti: {str(e)[:160]})")
        trovati = 0
        per_brand: dict[str, dict] = {}
        for it in items:
            vals = _strings(it)
            info = next((index[v] for v in vals if v in index), None)
            if not info:
                k = next((links[v] for v in vals if v in links), None)
                info = by_key.get(k) if k else None
            if not info:
                continue
            trovati += 1
            src = (it.get("latestMetrics") or {}).get("metrics") if isinstance(it.get("latestMetrics"), dict) else None
            m = {k: _num(src if isinstance(src, dict) else it, names) for k, names in METRICHE.items()}
            m = {k: (int(v) if v is not None else None) for k, v in m.items()}  # il portale li vuole interi (bigint): «1240.0» dava 400
            # tutte le altre metriche che Blotato dà (tempo di visione, follower, visite…): si tengono per scoprire cosa c'è davvero
            usati = {n for names in METRICHE.values() for n in names}
            altre = {}
            if isinstance(src, dict):
                for k2, v2 in src.items():
                    if k2 in usati:
                        continue
                    try:
                        altre[k2] = float(v2)
                    except (TypeError, ValueError):
                        pass
                chiavi = getattr(self, "_chiavi_metriche", {})
                chiavi.setdefault(info.get("platform") or "?", set()).update(src.keys())
                self._chiavi_metriche = chiavi
            if not any(v is not None for v in m.values()) and not getattr(self, "_logged_m", False):
                self.log(f"   (numeri vuoti, esempio latestMetrics: {str(it.get('latestMetrics'))[:300]})")
                self._logged_m = True
            link = next((v for v in vals if v.startswith("http") and "blotato" not in v), "")
            key = f"{info['brand']}|{info['pkg']}|{info['key']}"
            self.pub.portale.post(key, views=m["views"], likes=m["likes"], commenti=m["comments"], reach=m["reach"],
                                  condivisioni=m["shares"], salvataggi=m["saves"], numeri_at=datetime.now(timezone.utc).isoformat(),
                                  **({"link": link} if link else {}))
            self.pub.sheet.upsert("Numeri", key, Brand=info["brand"], **{
                "Giorno uscita": info["giorno"], "Account": info["account"], "Tipo": info["tipo"],
                "ID contenuto": info["cid"], "Views": m["views"], "Like": m["likes"], "Commenti": m["comments"],
                "Reach": m["reach"], "Condivisioni": m["shares"], "Salvataggi": m["saves"],
                "Aggiornato (ora Italia)": _it(self.pub.now), "Link": link})
            if info["cid"]:
                b = per_brand.setdefault(info["brand"], {})
                b.setdefault(info["cid"], {})[f"{info['account']} {info['tipo']}"] = {
                    **{k: v for k, v in m.items() if v is not None}, "giorno": info["giorno"],
                    "piattaforma": info.get("platform") or "", **({"altre": altre} if altre else {})}
        for pl, ks in (getattr(self, "_chiavi_metriche", {}) or {}).items():
            self.log(f"   metriche disponibili da Blotato per {pl}: {', '.join(sorted(ks))}")
        self.log(f"Numeri: {len(items)} post letti da Blotato, {trovati} del sistema, "
                 f"{sum(1 for b in per_brand.values() for c in b.values() for a in c.values() if a.get('views'))} con le views.")
        if self.gh:
            for brand, cont in per_brand.items():
                repo = REPOS.get(brand)
                old, _ = self.gh.read(repo, "MEMORIA/numeri.json")
                data = json.loads(old) if old else {"contenuti": {}}
                for cid, acc in cont.items():
                    dest = data["contenuti"].setdefault(cid, {})
                    for nome_acc, nuovo in acc.items():
                        vecchio = dest.get(nome_acc) or {}
                        # finestre confrontabili (Power, 2/12): fotografia dei numeri a 1, 3 e 7 giorni dall'uscita,
                        # presa solo nel giorno giusto (un post vecchio non riceve una finestra falsata)
                        try:
                            eta = (today - date.fromisoformat(nuovo.get("giorno", ""))).days
                        except ValueError:
                            eta = -1
                        for w in (1, 3, 7):
                            if f"g{w}" in vecchio:
                                nuovo[f"g{w}"] = vecchio[f"g{w}"]
                            elif w <= eta <= w + 1:
                                nuovo[f"g{w}"] = {k: nuovo[k] for k in METRICHE if nuovo.get(k) is not None}
                        dest[nome_acc] = nuovo
                data["aggiornato"] = _it(self.pub.now)
                ok = self.gh.write(repo, "MEMORIA/numeri.json", json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                                   "numeri dei post (social-publisher)")
                self.log(f"   numeri scritti nel cervello {brand}: {'ok' if ok else 'ERRORE'}")
                try:
                    self.analisi(brand, repo, data)
                except Exception as e:
                    self.log(f"   (analisi dei numeri {brand} non fatta: {str(e)[:200]})")
                try:
                    self.durate(brand, repo, data)
                except Exception as e:
                    self.log(f"   (durate {brand} non lette: {str(e)[:200]})")
                try:
                    self.baseline(brand, repo, data)
                except Exception as e:
                    self.log(f"   (baseline {brand} non scritta: {str(e)[:200]})")

    # ------------------------------------------------------------ durata dei reel (Power, 2/12 01:30)
    def durate(self, brand: str, repo: str, data: dict) -> None:
        """Scrive durata_s nella memoria di ogni reel pubblicato che non ce l'ha: la legge (ffprobe) dal video della sua
        consegna nel portale. Vale per quelli già usciti e per tutti i futuri; al massimo 15 per giro."""
        db = getattr(self.pub.portale, "db", None)
        if not db:
            return
        cartella = "MEMORIA/contenuti" if brand == "AXUX" else "MEMORIA/video"
        fatti = 0
        for cid, accs in data.get("contenuti", {}).items():
            if fatti >= 15 or not any("REEL" in a for a in accs):
                continue
            txt, _ = self.gh.read(repo, f"{cartella}/{cid}.json")
            if not txt:
                continue
            try:
                meta = json.loads(txt)
            except ValueError:
                continue
            if meta.get("durata_s"):
                continue
            righe = db.get("pub_consegne", select="files,created_at", contenuto_id=f"eq.{cid}", tipo="eq.REEL",
                           order="created_at.desc", limit="5") or []
            video = next((f.get("path") for r in righe for f in (r.get("files") or [])
                          if f.get("tipo") == "video" or str(f.get("nome", "")).endswith(".mp4")), None)
            if not video:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "v.mp4"
                db.download(video, dest)
                out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(dest)],
                                     capture_output=True, text=True, timeout=60).stdout.strip()
            try:
                dur = round(float(out), 1)
            except ValueError:
                continue
            meta["durata_s"] = dur
            if self.gh.write(repo, f"{cartella}/{cid}.json", json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
                             f"{cid} · durata {dur} s (social-publisher)"):
                fatti += 1
        if fatti:
            self.log(f"   durata scritta per {fatti} reel di {brand}")

    # ------------------------------------------------------------ baseline e misure (Power, 2/12 01:20)
    def baseline(self, brand: str, repo: str, data: dict) -> None:
        """MEMORIA/BASELINE.md (ogni 6 ore): il punto di partenza misurato sui contenuti già pubblicati, per account, così si
        vede se il Growth Engine 2.0 migliora davvero. Solo metriche che Blotato dà davvero (verificato il 2/12: Instagram
        tempo medio di visione, tempo totale, follower, visite e attività del profilo; YouTube tempo di visione e follower;
        TikTok solo views, like, commenti, condivisioni). Quelle che mancano sono dette chiaramente, mai stimate."""
        from statistics import median
        path = "MEMORIA/BASELINE.md"
        old, _ = self.gh.read(repo, path)
        if old and "<!-- ts:" in old:
            try:
                ts = datetime.fromisoformat(old.split("<!-- ts:", 1)[1].split(" -->", 1)[0])
                if datetime.now(timezone.utc) - ts < timedelta(hours=6):
                    return
            except ValueError:
                pass
        cartella = "MEMORIA/contenuti" if brand == "AXUX" else "MEMORIA/video"
        durate: dict[str, float] = {}
        gruppi: dict[str, list] = {}
        for cid, accs in data.get("contenuti", {}).items():
            for acc, n in accs.items():
                if isinstance(n, dict) and n.get("views"):
                    gruppi.setdefault(acc, []).append((cid, n))
                    if cid not in durate and "REEL" in acc:
                        txt, _ = self.gh.read(repo, f"{cartella}/{cid}.json")
                        try:
                            meta = json.loads(txt or "{}")
                            d = meta.get("durata_s") or meta.get("durata")
                            durate[cid] = float(d) if d else 0.0
                        except (ValueError, TypeError):
                            durate[cid] = 0.0
        def med(xs):
            xs = [x for x in xs if x is not None]
            return median(xs) if xs else None
        def pct(a, b):
            return (a / b * 100) if a is not None and b else None
        def f(x, perc=False, dec=0):
            return "n.d." if x is None else (f"{x:.2f}%" if perc else (f"{x:.{dec}f}" if dec else f"{int(round(x))}"))
        def al(n, k):
            v = (n.get("altre") or {}).get(k)
            return float(v) if v is not None else None
        L = [f"# {brand} · baseline delle misure", "",
             f"Aggiornata {_it(self.pub.now)} (ora Italia), ogni 6 ore, dai numeri veri dei post (Blotato → `MEMORIA/numeri.json`). "
             "È il punto di partenza del Growth Engine 2.0 (Power, 2/12): i contenuti nuovi si confrontano con questi valori, "
             "a parità di account e di finestra (1, 3 o 7 giorni dall'uscita). Il punteggio interno 85/100 non conta qui: decide il pubblico.", "",
             "Valori mediani per post. Condivisioni, salvataggi e follower sono rispetto alla copertura (reach) dove c'è, altrimenti rispetto alle views. "
             "«Vista media» = tempo medio di visione diviso la durata del video (solo reel con durata nota).", "",
             "| Account e tipo | post | views | reach | tempo medio di visione | vista media | like/views | condivisioni/copertura | salvataggi/copertura | follower per post | follower ogni 1000 di copertura | visite al profilo per post | views a 1 g | a 3 g | a 7 g |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for acc, ns in sorted(gruppi.items(), key=lambda t: -len(t[1])):
            base = lambda n: n.get("reach") or n.get("views")
            wt = [al(n, "watchTimeMsAvg") for _, n in ns]
            vista = [pct(al(n, "watchTimeMsAvg") / 1000 if al(n, "watchTimeMsAvg") is not None else None, durate.get(cid)) for cid, n in ns]
            L.append("| " + " | ".join([acc, str(len(ns)), f(med([n.get("views") for _, n in ns])), f(med([n.get("reach") for _, n in ns])),
                     ("n.d." if med(wt) is None else f"{med(wt) / 1000:.1f} s"), f(med(vista), True),
                     f(med([pct(n.get("likes"), n.get("views")) for _, n in ns]), True),
                     f(med([pct(n.get("shares", 0), base(n)) for _, n in ns]), True),
                     f(med([pct(n.get("saves", 0), base(n)) for _, n in ns]), True),
                     f(med([al(n, "followsCount") for _, n in ns]), dec=1),
                     f(med([(al(n, "followsCount") / base(n) * 1000) if al(n, "followsCount") is not None and base(n) else None for _, n in ns]), dec=1),
                     f(med([al(n, "profileVisitsCount") for _, n in ns]), dec=1),
                     *[f(med([(n.get(f"g{w}") or {}).get("views") for _, n in ns])) for w in (1, 3, 7)]]) + " |")
        # obiettivi interni progressivi per i reel da 25–35 s (Power, 2/12 01:30): non benchmark universali né garanzie
        reel = [(cid, n) for acc, ns in gruppi.items() if "REEL" in acc for cid, n in ns
                if 25 <= (durate.get(cid) or 0) <= 35 and al(n, "watchTimeMsAvg") is not None]
        wt_m = med([al(n, "watchTimeMsAvg") / 1000 for _, n in reel])
        vm_m = med([pct(al(n, "watchTimeMsAvg") / 1000, durate.get(cid)) for cid, n in reel])
        def livello(x, soglie):
            if x is None:
                return "n.d."
            raggiunti = sum(1 for t in soglie if x >= t)
            return ["sotto il primo obiettivo", "primo obiettivo raggiunto", "secondo obiettivo raggiunto", "terzo obiettivo raggiunto"][raggiunti]
        L += ["", "## Obiettivi interni dei reel da 25–35 secondi (Power, 2/12)", "",
              "Obiettivi progressivi, non benchmark universali né garanzie di viralità. Misurati sui reel Instagram e YouTube con tempo di visione.", "",
              "| Misura | Obiettivi | Oggi (mediana) | Stato |", "|---|---|---|---|",
              f"| Tempo medio di visualizzazione | 10 s → 15 s → oltre 20 s | {'n.d.' if wt_m is None else f'{wt_m:.1f} s'} ({len(reel)} reel) | {livello(wt_m, (10, 15, 20))} |",
              f"| Percentuale media visualizzata | 35% → 50% → oltre 65% | {f(vm_m, True)} | {livello(vm_m, (35, 50, 65))} |",
              "| Condivisioni e salvataggi rispetto alla copertura | in crescita rispetto alla tabella sopra | vedi tabella | si confronta ogni 6 ore |",
              "| Follower per contenuto | in crescita | vedi tabella | si confronta ogni 6 ore |",
              "| Visite al profilo per contenuto | in crescita | vedi tabella | si confronta ogni 6 ore |", "",
              "Il gancio ferma l'utente, il contenuto lo trattiene, il valore lo convince a seguirci, il prodotto lo converte (Power, 2/12): "
              "non basta migliorare i primi 3 secondi, il video deve tenere vivo l'interesse fino alla fine.", ""]
        L += ["", "## Le misure chieste da Power e cosa dà davvero Blotato (verificato il 2/12 sui dati arrivati)", "",
              "| Misura | Instagram | YouTube | TikTok |", "|---|---|---|---|",
              "| Retention nei primi 3 secondi | no | no | no |",
              "| Tempo medio di visualizzazione | sì (`watchTimeMsAvg`) | sì (`watchTimeMsAvg`) | no |",
              "| Percentuale di completamento | no; si usa la «vista media» (tempo medio / durata) | percentuale media vista solo con il piano Team/Agency di Blotato | no |",
              "| Condivisioni rispetto alla copertura | sì | condivisioni sì, copertura no | condivisioni sì, copertura no |",
              "| Salvataggi rispetto alla copertura | sì | no | no |",
              "| Follower acquisiti per contenuto | sì (`followsCount`) | sì (`followsCount`) | no |",
              "| Visite al profilo | sì (`profileVisitsCount`, `profileActivityCount`) | no | no |",
              "| Visite al sito e prove gratuite | no: link in bio tracciato e dati del sito | no | no |", "",
              "I numeri delle colonne nuove (tempo di visione, follower, visite) si raccolgono dal 2/12: i post più vecchi li ricevono man mano che Blotato li rilegge.",
              "Le misure non disponibili non si stimano e non si inventano.", "",
              f"<!-- ts:{datetime.now(timezone.utc).isoformat()} -->", ""]
        ok = self.gh.write(repo, path, "\n".join(L), f"baseline delle misure {brand} (social-publisher)")
        self.log(f"   baseline {brand}: {'ok' if ok else 'ERRORE'} ({sum(len(v) for v in gruppi.values())} post)")

    # ------------------------------------------------------------ analisi dei numeri (Power, 30/11 17:50)
    def analisi(self, brand: str, repo: str, data: dict) -> None:
        """Ogni 6 ore scrive MEMORIA/ANALISI_NUMERI.md nel cervello del brand: cosa va di più, cosa di meno, per linea,
        argomento e account. Le chat lo leggono prima di scegliere argomento, hook e linea (si produce di più di ciò che va)."""
        path = "MEMORIA/ANALISI_NUMERI.md"
        old, _ = self.gh.read(repo, path)
        if old and "<!-- ts:" in old:
            try:
                ts = datetime.fromisoformat(old.split("<!-- ts:", 1)[1].split(" -->", 1)[0])
                if datetime.now(timezone.utc) - ts < timedelta(hours=6):
                    return
            except ValueError:
                pass
        cartella = "MEMORIA/contenuti" if brand == "AXUX" else "MEMORIA/video"
        today = self.pub.now.astimezone(self.tz).date()
        righe = []
        for cid, accs in data.get("contenuti", {}).items():
            tot = {k: 0.0 for k in METRICHE}
            giorni, per_acc, wts = [], {}, []
            for acc, n in accs.items():
                if not isinstance(n, dict):
                    continue
                for k in METRICHE:
                    if isinstance(n.get(k), (int, float)):
                        tot[k] += n[k]
                if n.get("giorno"):
                    giorni.append(n["giorno"])
                per_acc[acc.rsplit(" ", 1)[0]] = n.get("views") or 0
                w = (n.get("altre") or {}).get("watchTimeMsAvg")
                if w:
                    wts.append(float(w) / 1000)
            uscita = min(giorni) if giorni else ""
            eta = (today - date.fromisoformat(uscita)).days if uscita else 0
            meta_txt, _ = self.gh.read(repo, f"{cartella}/{cid}.json")
            try:
                meta = json.loads(meta_txt or "{}")
            except ValueError:
                meta = {}
            hook = meta.get("hook")
            hook = (hook.get("clip") or hook.get("nome") or "") if isinstance(hook, dict) else (hook or "")
            v = tot["views"]
            inter = tot["likes"] + 2 * tot["comments"] + 3 * tot["shares"] + 2 * tot["saves"]
            righe.append({"id": cid, "nome": (meta.get("nome") or "")[:70], "linea": meta.get("linea") or meta.get("formato") or ("reel" if cid[:1] in "AV" else "carosello"),
                          "argomento": meta.get("argomento") or (meta.get("evento") or "")[:40] or "?", "tipo": meta.get("tipo") or "",
                          "hook": str(hook)[:50], "uscita": uscita, "eta": eta, "views": v, "inter": inter,
                          "tasso": (inter / v * 100) if v else 0.0, "per_acc": per_acc, **{k: tot[k] for k in METRICHE},
                          # caratteristiche creative (Power, 2/12 01:30): si confrontano con i risultati veri
                          **{f"c_{k}": str(meta.get(k) or "")[:40] for k in CARATTERISTICHE},
                          "c_durata": _fascia(meta.get("durata_s")), "wt": (sum(wts) / len(wts)) if wts else None})
        maturi = [r for r in righe if r["eta"] >= 2 and r["views"]]
        maturi.sort(key=lambda r: r["views"], reverse=True)

        def gruppi(chiave):
            g: dict[str, list] = {}
            for r in maturi:
                g.setdefault(r[chiave] or "?", []).append(r)
            out = [(k, len(x), sum(y["views"] for y in x) / len(x), sum(y["tasso"] for y in x) / len(x)) for k, x in g.items()]
            return sorted(out, key=lambda t: t[2], reverse=True)

        def riga(r):
            acc = ", ".join(f"{a} {int(v)}" for a, v in sorted(r["per_acc"].items(), key=lambda t: -t[1]) if v)
            return (f"- **{r['id']}** {r['nome']} · {r['linea']} · {r['argomento']} · uscito {r['uscita']}: "
                    f"**{int(r['views'])} views**, {int(r['likes'])} like, {int(r['comments'])} commenti, {int(r['shares'])} condivisioni, "
                    f"{int(r['saves'])} salvataggi, interazione {r['tasso']:.1f}%" + (f" ({acc})" if acc else ""))

        L = [f"# {brand} · cosa funziona dai numeri", "",
             f"Aggiornato {_it(self.pub.now)} (ora Italia) da social-publisher, ogni 6 ore, dai numeri di Blotato "
             f"(`MEMORIA/numeri.json`). Si contano solo i contenuti usciti da almeno 2 giorni ({len(maturi)} su {len(righe)}).",
             "", "**Come si usa (Power, 30/11):** prima di scegliere argomento, linea e hook si legge questo file: si fa di più di "
             "quello che sta in alto, si evita quello che sta in fondo, e circa 1 contenuto su 5 prova una variante nuova "
             "(argomento, hook o copertina diversi) per scoprire cose nuove. I numeri valgono più delle idee.", ""]
        if not maturi:
            L += ["Ancora nessun contenuto con numeri da almeno 2 giorni: si continua a variare.", ""]
        else:
            n = max(1, min(5, len(maturi) // 3))
            L += ["## Vanno di più", *[riga(r) for r in maturi[:n]], "",
                  "## Vanno di meno", *[riga(r) for r in maturi[-n:][::-1]], ""]
            for titolo, chiave in (("Per linea / formato", "linea"), ("Per argomento", "argomento")):
                L += [f"## {titolo} (media views, interazione)"]
                L += [f"- {k}: {int(v)} views di media su {c} contenuti, interazione {t:.1f}%" for k, c, v, t in gruppi(chiave)]
                L += [""]
            for k in (*[c for c in CARATTERISTICHE if c != "argomento"], "durata"):
                g = [t for t in gruppi(f"c_{k}") if t[0] and t[0] != "?"]
                if g:
                    L += [f"## Per {CARATTERISTICHE.get(k, 'durata')} (media views, interazione)"]
                    def wt_di(a, k=k):
                        xs = [r["wt"] for r in maturi if r[f"c_{k}"] == a and r["wt"]]
                        return f", tempo medio di visione {sum(xs) / len(xs):.1f} s" if xs else ""
                    L += [f"- {a}: {int(v)} views di media su {c} contenuti, interazione {t:.1f}%{wt_di(a)}" for a, c, v, t in g]
                    L += [""]
            acc: dict[str, list] = {}
            for r in maturi:
                for a, v in r["per_acc"].items():
                    acc.setdefault(a, []).append(v)
            L += ["## Per account (media views)", *[f"- {a}: {int(sum(v) / len(v))} su {len(v)} post"
                                                    for a, v in sorted(acc.items(), key=lambda t: -sum(t[1]) / len(t[1]))], ""]
            g = gruppi("linea")
            if len(g) >= 2 and g[0][2] > 0:
                L += ["## In breve", f"- La linea che rende di più è **{g[0][0]}** ({int(g[0][2])} views di media), "
                      f"quella che rende di meno **{g[-1][0]}** ({int(g[-1][2])}).",
                      f"- Il contenuto migliore finora è **{maturi[0]['id']}** ({maturi[0]['nome']}): partire da lì per i prossimi.", ""]
        giovani = [r for r in righe if r["eta"] < 2]
        if giovani:
            L += [f"Usciti da meno di 2 giorni (ancora presto per giudicare): {', '.join(r['id'] for r in giovani)}.", ""]
        L += [f"<!-- ts:{datetime.now(timezone.utc).isoformat()} -->", ""]
        ok = self.gh.write(repo, path, "\n".join(L), f"analisi dei numeri {brand} (social-publisher)")

        self.log(f"   analisi dei numeri {brand}: {'ok' if ok else 'ERRORE'} ({len(maturi)} contenuti maturi)")

    # ------------------------------------------------------------ chi lavora
    def chi_lavora(self) -> None:
        if not self.gh:
            self.pub.sheet.replace("Chi lavora", [["", "", "Serve il secret BRAIN_TOKEN su GitHub per vedere le chat", "", "", ""]])
            return
        rows = []
        now = datetime.now(timezone.utc)
        for brand, repo in REPOS.items():
            lista = self.gh.get(repo, "MEMORIA/sessioni") or []
            for f in lista if isinstance(lista, list) else []:
                if not f.get("name", "").endswith(".json"):
                    continue
                txt, _ = self.gh.read(repo, f["path"])
                try:
                    r = json.loads(txt or "{}")
                    t = datetime.fromisoformat(r.get("ultimo") or r.get("ultimo_utc") or "")
                    if t.tzinfo is None:
                        t = t.replace(tzinfo=ROME)
                except Exception:
                    continue
                age = (now - t).total_seconds() / 60
                if age > 24 * 60:
                    continue
                stato = "chiusa" if r.get("stato") == "chiusa" else "ATTIVA" if age < 45 else "ferma"
                rows.append([brand, r.get("chi", f["name"]), r.get("cosa", ""), r.get("video") or r.get("id", ""),
                             _it(t), stato])
        rows.sort(key=lambda r: ({"ATTIVA": 0, "ferma": 1, "chiusa": 2}[r[5]], r[4]), reverse=False)
        self.pub.portale.esterne([{"chiave": f"{r[0]}|{r[1]}", "brand": r[0], "chi": r[1], "cosa": r[2], "contenuto": r[3],
                                   "ultimo": datetime.strptime(r[4], "%Y-%m-%d %H:%M").replace(tzinfo=ROME).isoformat(), "stato": r[5]}
                                  for r in rows if not r[1].startswith("studio-hub")])
        self.pub.sheet.replace("Chi lavora", rows or [["", "", "nessuna chat nelle ultime 24 ore", "", "", ""]])

    def run(self) -> None:
        for step in (self.calendario, self.numeri, self.chi_lavora):
            try:
                step()
            except Exception as e:
                self.log(f"(centro di controllo, {step.__name__}: {str(e)[:200]})")
