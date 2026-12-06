"""Çalışan süreç girişi: `python -m ajan.calistir` (baslat.py bunu alt süreç olarak başlatır)."""
import os
import sys

from .dongu import ana

if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    port = int(os.environ["OZ_PORT"]) if os.environ.get("OZ_PORT") else None
    sys.exit(ana(port=port, tarayici=os.environ.get("OZ_TARAYICI") == "1"))
