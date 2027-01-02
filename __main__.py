import asyncio

from .userbot import main


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 Compagnon déconnecté proprement. Session Telegram conservée.", flush=True)
