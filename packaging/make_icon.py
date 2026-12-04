"""Generate the Windows icon from the approved app artwork."""
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def main():
    with Image.open(ROOT / "static" / "logo.png") as source:
        source.convert("RGBA").save(
            ROOT / "packaging" / "versocon.ico", sizes=[(size, size) for size in SIZES]
        )


if __name__ == "__main__":
    main()
