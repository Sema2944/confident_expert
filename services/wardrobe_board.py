"""Нумерованный коллаж гардероба. Общий для Telegram и MAX."""

from io import BytesIO

_TILE = 240
_PAD = 16
_COLUMNS = 4


def render_numbered_collage(tiles: list[tuple[int, bytes | None]]) -> bytes:
    """Плитки с номерами. Пустое фото — серая плитка, не ошибка."""
    from PIL import Image, ImageDraw, ImageFont

    if not tiles:
        raise ValueError("empty collage")
    columns = _COLUMNS
    rows = (len(tiles) + columns - 1) // columns
    width = columns * _TILE + _PAD * (columns + 1)
    height = rows * _TILE + _PAD * (rows + 1)
    canvas = Image.new("RGB", (width, height), (245, 242, 236))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    for index, (number, raw) in enumerate(tiles):
        column = index % columns
        row = index // columns
        x = _PAD + column * (_TILE + _PAD)
        y = _PAD + row * (_TILE + _PAD)
        photo = _open_tile(raw)
        if photo is None:
            draw.rectangle([x, y, x + _TILE - 1, y + _TILE - 1], fill=(214, 210, 204))
        else:
            photo.thumbnail((_TILE, _TILE))
            left = x + (_TILE - photo.width) // 2
            top = y + (_TILE - photo.height) // 2
            canvas.paste(photo, (left, top))
        draw.ellipse([x + 8, y + 8, x + 52, y + 52], fill=(24, 24, 24))
        label = str(number)
        draw.text((x + 22, y + 18), label, fill=(255, 255, 255), font=font)
    output = BytesIO()
    canvas.save(output, format="JPEG", quality=85)
    return output.getvalue()


def _open_tile(raw: bytes | None):
    from PIL import Image

    if not raw:
        return None
    try:
        image = Image.open(BytesIO(raw)).convert("RGB")
        image.load()
        return image
    except Exception:
        return None
