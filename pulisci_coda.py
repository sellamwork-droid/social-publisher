"""Toglie dalla coda di una chat i messaggi di Power ripetuti (Power, 29/11: «Riprova da dove eri rimasta» mandato 9 volte
a PC spento). Tiene l'ultimo messaggio in coda e segna gli altri «fatto». CHAT="volwick-t2"."""
from __future__ import annotations

import os

from portale import connect


def main() -> None:
    supa = connect()
    if not supa:
        raise SystemExit("Portale non collegato")
    chat = os.environ["CHAT"].strip()
    coda = supa.get("pub_messages", select="id,testo,created_at", chat_id=f"eq.{chat}", autore="eq.power", stato="eq.nuovo", order="created_at.asc")
    print(f"{chat}: {len(coda)} messaggi in coda")
    tieni = 0 if os.environ.get("TUTTI") == "1" else 1   # TUTTI=1: toglie anche l'ultimo (un messaggio mandato per sbaglio)
    for m in (coda if not tieni else coda[:-1]):
        supa.patch("pub_messages", {"id": m["id"]}, {"stato": "fatto"})
        print(f"tolto: {m['created_at'][:16]} {m['testo'][:60]!r}")
    if coda and tieni:
        print(f"resta: {coda[-1]['created_at'][:16]} {coda[-1]['testo'][:60]!r}")


if __name__ == "__main__":
    main()
