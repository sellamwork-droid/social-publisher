"""Sblocca una consegna da approvare ferma solo per la voce (Power, 29/11 01:55: «fammi confermare ora anche così»).

Dal 29/11 una voce diversa da quella di riferimento è un avviso, non un errore. Le consegne arrivate prima restano con
l'errore «voce non confermata»: questo lo sposta negli avvisi. SBLOCCA="A0027:IT" (solo le consegne da approvare).
"""
from __future__ import annotations

import os

from portale import connect


def main() -> None:
    supa = connect()
    if not supa:
        raise SystemExit("Portale non collegato")
    cid, _, lin = os.environ["SBLOCCA"].strip().partition(":")
    for r in supa.get("pub_consegne", select="id,stato,versione,controllo", contenuto_id=f"eq.{cid}", lingua=f"eq.{lin or 'IT'}"):
        if r["stato"] != "da_approvare":
            continue
        c = r.get("controllo") or {}
        err = c.get("errori") or []
        voce = [e for e in err if e.startswith("voce non confermata")]
        if not voce:
            print(f"{cid} {lin} v{r.get('versione')}: nessun errore di voce"); continue
        resto = [e for e in err if e not in voce]
        c["errori"] = resto
        c["avvisi"] = (c.get("avvisi") or []) + [v.replace("voce non confermata", "voce diversa da quella di riferimento").replace(", rigenerala", "") for v in voce]
        c["ok"] = not resto
        supa.patch("pub_consegne", {"id": r["id"]}, {"controllo": c})
        print(f"{cid} {lin} v{r.get('versione')}: voce spostata negli avvisi, errori rimasti {len(resto)}")


if __name__ == "__main__":
    main()
