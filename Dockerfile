FROM python:3.12-slim

WORKDIR /app

RUN useradd --create-home --uid 10001 bot

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

ARG U2NETP_SHA256=309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8
RUN mkdir -p /opt/models \
 && python -c "import hashlib,sys,urllib.request; u='https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx'; d=urllib.request.urlopen(u,timeout=120).read(); h=hashlib.sha256(d).hexdigest(); sys.exit('bad sha256 '+h) if h!='${U2NETP_SHA256}' else open('/opt/models/u2netp.onnx','wb').write(d)" \
 && chmod 0444 /opt/models/u2netp.onnx
ENV CUTOUT_MODEL_PATH=/opt/models/u2netp.onnx

COPY . .
RUN chown -R bot:bot /app

USER bot

ENV PORT=10000
EXPOSE 10000

CMD ["python", "-m", "bot.webhook_main"]
