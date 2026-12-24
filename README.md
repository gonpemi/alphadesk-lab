# AlphaDesk Trading Lab (Paper Trading 200€ · Reto 30 Días)

Laboratorio cuantitativo con pipeline de **7 agentes**, backtesting histórico real, radar **Smart Money (Hyperliquid)**, **News Sentinel** y **Radar de Acciones por catalizadores sectoriales**.

> **Solo Paper Trading.** No ejecuta órdenes con dinero real ni requiere claves privadas.

## Ver en vivo 24/7 (sin PC encendido)

- **Dashboard Web (GitHub Pages):** https://gonpemi.github.io/alphadesk-lab/
- **Resumen rápido para móvil:** [`STATUS.md`](./STATUS.md)

Un workflow de **GitHub Actions** (`.github/workflows/paper_cycle.yml`) ejecuta un ciclo completo cada **15 minutos** de forma gratuita y actualiza automáticamente `data/paper_desk.db`, `data/live_state.json`, `docs/` y `STATUS.md`.

## Uso local

```powershell
python -m pip install -r requirements.txt
python start_desk.py
```

Abre **`http://127.0.0.1:8787`** en tu navegador.
