"""Your attachments, kept with the task they belong to and deleted when it is completed."""

import asyncio
import shutil
from pathlib import Path

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
# Text up to this size goes into the message, about a tenth of Qwen's 262k-token window.
# Anything longer is read from the file in parts, so there is no page limit.
INLINE = 80_000


async def _pdf_text(path, target):
    process = await asyncio.create_subprocess_exec(
        "pdftotext", "-layout", str(path), str(target), stderr=asyncio.subprocess.DEVNULL)
    await process.wait()


def kept(folder):
    """Files you attached; the text copies made from PDFs are not listed."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if not p.name.endswith(".pdf.txt"))


async def save(folder, incoming):
    """Move new files into the folder and give every PDF a readable text copy."""
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for source in incoming:
        target = folder / source.name
        shutil.move(source, target)
        if target.suffix.lower() == ".pdf":
            await _pdf_text(target, Path(f"{target}.txt"))
        saved.append(target)
    return saved


def copy(source, folder):
    """Bring files from the chat into a task. Returns the ones it did not have yet."""
    added = []
    for path in kept(source):
        target = folder / path.name
        if not target.exists():
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target)
            if Path(f"{path}.txt").exists():
                shutil.copy(f"{path}.txt", f"{target}.txt")
            added.append(target)
    return added


def discard(folder):
    shutil.rmtree(folder, ignore_errors=True)


def describe(new, where, can_read):
    """What to tell a harness about new files: (images to attach, text)."""
    images, parts, room = [], [], INLINE
    for path in new:
        kind = path.suffix.lower()
        if kind in IMAGES:
            images.append(path)
            parts.append(f"{where(path)} (image)")
            continue
        source = Path(f"{path}.txt") if kind == ".pdf" else path
        data = source.read_bytes() if source.exists() else b""
        text = "" if b"\0" in data else data.decode(errors="replace")
        if not text.strip():
            if kind == ".pdf":
                parts.append(f"{where(path)} is a PDF with no text layer. Turn the pages you "
                             f"need into images with `pdftoppm -png -r 80 -f N -l M` and look "
                             f"at them.")
            else:
                parts.append(f"{where(path)} is not a text file; open it with a suitable tool.")
        elif len(text) <= room or not can_read:
            room -= len(text)
            parts.append(f"--- {where(path)} ---\n{text}\n--- end of {path.name} ---")
        else:
            pages = (" For charts or layout, turn pages into images with `pdftoppm`."
                     if kind == ".pdf" else "")
            parts.append(f"{where(source)} is long ({len(text):,} characters). Search it "
                         f"first (grep or your search tool), then read around the matches in parts "
                         f"of under 300 lines; bigger reads get cut off. Open it before answering, "
                         f"and if you can't find something say so; never guess.{pages}")
    return images, "\n".join(parts)
