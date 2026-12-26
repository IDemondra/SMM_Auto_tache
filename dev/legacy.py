"""Ancien lanceur SMM et données de compatibilité dans smm/legacy."""
import asyncio
import sys
from pathlib import Path

from smm import userbot


if __name__ == "__main__":
    asyncio.run(userbot.main(Path(__file__).resolve().parents[1] / "legacy", legacy=True))
else:
    sys.modules[__name__] = userbot
