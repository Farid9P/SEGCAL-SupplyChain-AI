FROM python:3.12-slim
RUN --mount=type=secret,id=segcal_host_ca,required=false if [ -f /run/secrets/segcal_host_ca ]; then cp /run/secrets/segcal_host_ca /usr/local/share/ca-certificates/segcal-host.crt && update-ca-certificates; fi
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt PIP_CERT=/etc/ssl/certs/ca-certificates.crt
RUN pip install --no-cache-dir "flask>=3,<4" "reportlab>=4" "pypdf>=5" "openpyxl>=3.1,<4" tzdata
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
