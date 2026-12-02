"""Entry point of the packaged Aegis trader (PyInstaller builds aegis-trader.exe from this file).

    aegis-trader.exe [trader options]            trade (see aegis_live)
    aegis-trader.exe backtest [backtest options] backtest strategy files (see aegis_studio)
    aegis-trader.exe agents --config FILE        trade memory, Telegram operator, repair agent
"""
import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "backtest":
        from aegis_studio.backtest import main as backtest

        raise SystemExit(backtest(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "agents":
        from aegis_agents.__main__ import main as agents

        raise SystemExit(agents(sys.argv[2:]))
    from aegis_live.__main__ import main

    main()
