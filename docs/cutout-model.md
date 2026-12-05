# Модель вырезки u2netp

Бот вырезает фон один раз при загрузке вещи. Веса в репозиторий не коммитятся.

## Откуда берётся файл

Dockerfile после `pip install` и до `COPY . .` скачивает

`https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx`

и кладёт его в `/opt/models/u2netp.onnx` (root, режим `0444`).

Ожидаемый SHA256:

`309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8`

Размер 4574861 байт. Если сумма не совпала, сборка останавливается.
Переменная `CUTOUT_MODEL_PATH` по умолчанию указывает на этот файл.
`CUTOUT_ENABLED` по умолчанию `false`: вырезка не запускается, пока флаг не включён.

## Если GitHub Releases недоступен при сборке

Скачать файл отдельно, проверить SHA256 и положить его рядом с Dockerfile
под именем `u2netp.onnx`. В Dockerfile вместо `RUN python -c ...` оставить:

```dockerfile
COPY u2netp.onnx /opt/models/u2netp.onnx
RUN chmod 0444 /opt/models/u2netp.onnx
```

Сам файл в git не добавлять.

## Лицензия модели

U²-Net (Xuebin Qin et al.) распространяется под Apache-2.0:
https://github.com/xuebinqin/U-2-Net

Файл `u2netp.onnx` — облегчённый вариант той же архитектуры из релиза rembg v0.0.0.
В образ попадает только он, около 4.6 МБ весов.
Размер onnxruntime и numpy зависит от сборки. На локальном Python 3.13 пакет onnxruntime 1.32 занимает 52 МБ, numpy 30 МБ и numpy.libs 20 МБ. Чистый venv на `python:3.12-slim` здесь не собирался, поэтому в requirements версии оставлены диапазонами.
Не используются rembg, u2net, isnet, BiRefNet, segformer и платные API вырезки.

## Шрифты коллажа

`assets/fonts/DejaVuSerif.ttf` и `DejaVuSerif-Bold.ttf` — DejaVu fonts 2.37.
Основа Bitstream Vera, изменения DejaVu. Текст лицензии лежит рядом: `assets/fonts/LICENSE`.
Образ `python:3.12-slim` системного DejaVu не содержит, поэтому файлы лежат в репозитории.
