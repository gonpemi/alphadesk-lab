# AlphaDesk Trading Lab — Reglas del Workspace

Este proyecto (`inversiones`) es un laboratorio cuantitativo de trading algorítmico con backtesting histórico real, análisis de *Smart Money* (Hyperliquid) y motor de *Paper Trading* con un capital base de 200€.

## Reglas obligatorias
1. **Paper Trading primero siempre:** Ningún agente ni script puede ejecutar órdenes con dinero real ni pedir claves privadas de wallets mientras no se haya validado una estrategia en backtest *out-of-sample* y semanas de *Paper Trading*.
2. **Backtesting honesto:** Toda simulación debe incluir comisiones reales de mercado (maker/taker) y *slippage* estimado. Nunca presentar métricas brutas sin costes.
3. **Gestión de riesgo estricta (base 200€):**
   - Riesgo máximo por operación: 1%–2% del capital (2€–4€ en una cuenta de 200€).
   - Máximo de posiciones abiertas simultáneas: 3.
   - Toda posición debe tener *stop-loss* desde el inicio y *time-stop* para evitar bloqueos de capital.
   - *Circuit breaker*: pausar nuevas entradas si el drawdown diario supera el 6% o el drawdown acumulado supera el 15%.
4. **Anti-overfitting:** Al optimizar parámetros (como ventanas horarias UTC), evaluar siempre *out-of-sample* (entrenamiento vs. validación) y reportar con transparencia cuando una estrategia no bate a *buy & hold* o tiene esperanza matemática negativa.
5. **Separación IA vs. Ejecución:** Los agentes de Antigravity investigan, auditan, optimizan y supervisan vía herramientas MCP y Skills; el motor Python ejecuta reglas deterministas.
